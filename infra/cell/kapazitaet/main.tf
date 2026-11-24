# The capacity rule of spec.kapazitaet of the account file (E-89, spec 11 E6.12), apart from infra/cell so that
# kapazitaet.tftest.hcl checks it offline; the output precondition of cluster in ../main.tf refuses the plan when passt is false.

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
  description = "The compute of the root: per node group or instance its instance types and its count at max_size."
  type = list(object({
    typen  = list(string)
    anzahl = number
  }))
}

output "passt" {
  description = "Every type is listed and within vcpuJeInstanz, and the counts stay within instanzen and vcpuGesamt."
  value = try(
    alltrue([for r in var.rechner : alltrue([for t in r.typen : lookup(var.kapazitaet.vcpu, t, var.kapazitaet.vcpuJeInstanz + 1) <= var.kapazitaet.vcpuJeInstanz])]) &&
    sum(concat([0], [for r in var.rechner : r.anzahl])) <= var.kapazitaet.instanzen &&
    sum(concat([0], [for r in var.rechner : r.anzahl * max([for t in r.typen : var.kapazitaet.vcpu[t]]...)])) <= var.kapazitaet.vcpuGesamt,
    false
  )
}
