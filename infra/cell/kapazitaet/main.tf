# The one capacity rule of spec.kapazitaet of the account file (docs/SPEC.md 4.1): managed node groups
# at max_size, the NAT instance, and declared Karpenter pool CPU limits (shared, sandboxed when it declares limits, and
# normen-prover-amd64 when governance.proverTools is active) are checked as one sum against spec.kapazitaet.vcpuGesamt.
# Both infra/cell/main.tf and infra/konten/check.py call this module, and kapazitaet.tftest.hcl checks it offline.

variable "kapazitaet" {
  description = "spec.kapazitaet of the account file."
  type = object({
    vcpuJeInstanz = number
    instanzen     = number
    vcpuGesamt    = number
    vcpu          = map(number)
  })
}

variable "rechner" {
  description = "The managed compute of the root: per node group or instance its instance types and its count at max_size."
  type = list(object({
    typen  = list(string)
    anzahl = number
  }))
}

variable "pools" {
  description = "CPU limits of declared Karpenter pools (shared, sandboxed when it declares limits.cpu, and normen-prover-amd64 when governance.proverTools is active), each a positive Kubernetes CPU quantity string."
  type        = map(string)
  default     = {}
}

variable "pool_vcpu_je_instanz" {
  description = "Maximum vCPU per instance allowed by fixed-size Karpenter pools (e.g. normen-prover-amd64 allowing large/xlarge up to 4 vCPU), checked against spec.kapazitaet.vcpuJeInstanz."
  type        = map(number)
  default     = {}
}

locals {
  rechner_typen_befunde = flatten([
    for idx, r in var.rechner : concat(
      length(r.typen) == 0 ? ["managed compute entry ${idx} lists no instance types"] : [],
      r.anzahl < 0 ? ["managed compute entry ${idx} has negative count (${r.anzahl})"] : [],
      [
        for t in r.typen : (
          !contains(keys(var.kapazitaet.vcpu), t)
          ? "instance type ${t} is not listed in spec.kapazitaet.vcpu"
          : (
            var.kapazitaet.vcpu[t] <= 0
            ? "instance type ${t} has non-positive vCPU (${var.kapazitaet.vcpu[t]})"
            : (
              var.kapazitaet.vcpu[t] > var.kapazitaet.vcpuJeInstanz
              ? "instance type ${t} (${var.kapazitaet.vcpu[t]} vCPU) exceeds spec.kapazitaet.vcpuJeInstanz (${var.kapazitaet.vcpuJeInstanz})"
              : null
            )
          )
        )
      ]
    )
  ])
  rechner_befunde = [for b in local.rechner_typen_befunde : b if b != null]

  instanzen = sum(concat([0], [for r in var.rechner : r.anzahl]))
  instanzen_befunde = (
    alltrue([for r in var.rechner : r.anzahl >= 0]) && local.instanzen > var.kapazitaet.instanzen
    ? ["managed compute needs ${local.instanzen} instances, exceeding spec.kapazitaet.instanzen (${var.kapazitaet.instanzen})"]
    : []
  )

  pool_raw = {
    for name, raw in var.pools : name => raw != null ? raw : ""
  }
  pool_vcpu = {
    for name, raw in local.pool_raw : name => (
      can(regex("^[0-9]+m$", raw)) ? tonumber(trimsuffix(raw, "m")) / 1000 :
      can(regex("^[0-9]+(\\.[0-9]+)?$", raw)) ? tonumber(raw) : null
    )
  }
  pool_befunde = [
    for name in sort(keys(local.pool_raw)) :
    "Karpenter pool ${name} CPU limit (${local.pool_raw[name]}) is not a positive CPU quantity"
    if local.pool_vcpu[name] == null || local.pool_vcpu[name] <= 0
  ]
  pool_instanz_befunde = [
    for name in sort(keys(var.pool_vcpu_je_instanz)) : (
      var.pool_vcpu_je_instanz[name] <= 0
      ? "Karpenter pool ${name} max vCPU per instance (${var.pool_vcpu_je_instanz[name]}) must be positive"
      : "Karpenter pool ${name} (up to ${var.pool_vcpu_je_instanz[name]} vCPU per instance) exceeds spec.kapazitaet.vcpuJeInstanz (${var.kapazitaet.vcpuJeInstanz})"
    )
    if var.pool_vcpu_je_instanz[name] <= 0 || var.pool_vcpu_je_instanz[name] > var.kapazitaet.vcpuJeInstanz
  ]

  rechner_vcpu = (
    length(local.rechner_befunde) == 0
    ? sum(concat([0], [for r in var.rechner : r.anzahl * max([for t in r.typen : var.kapazitaet.vcpu[t]]...)]))
    : null
  )
  pools_vcpu = (
    length(local.pool_befunde) == 0
    ? sum(concat([0], [for v in values(local.pool_vcpu) : v]))
    : null
  )
  gesamt_vcpu = (
    local.rechner_vcpu != null && local.pools_vcpu != null
    ? local.rechner_vcpu + local.pools_vcpu
    : null
  )
  pool_detail = join(", ", [for k in sort(keys(local.pool_raw)) : "${k}=${local.pool_raw[k]}"])
  vcpu_befunde = (
    local.gesamt_vcpu != null && local.gesamt_vcpu > var.kapazitaet.vcpuGesamt
    ? [
      length(var.pools) > 0
      ? "total vCPU (${local.gesamt_vcpu}: ${local.rechner_vcpu} managed + ${local.pools_vcpu} Karpenter pools [${local.pool_detail}]) exceeds spec.kapazitaet.vcpuGesamt (${var.kapazitaet.vcpuGesamt})"
      : "total vCPU (${local.gesamt_vcpu}) exceeds spec.kapazitaet.vcpuGesamt (${var.kapazitaet.vcpuGesamt})"
    ]
    : []
  )

  befunde = concat(local.rechner_befunde, local.instanzen_befunde, local.pool_befunde, local.pool_instanz_befunde, local.vcpu_befunde)
  ergebnis = {
    passt   = length(local.befunde) == 0
    befunde = local.befunde
  }
}

output "passt" {
  description = "Every type is listed and within vcpuJeInstanz, managed counts stay within instanzen, and managed plus Karpenter pool vCPU stay within vcpuGesamt."
  value       = local.ergebnis.passt
}

output "befunde" {
  description = "List of capacity violations (empty when passt is true)."
  value       = local.ergebnis.befunde
}
