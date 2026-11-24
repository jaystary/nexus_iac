# Test-only override for mock-provider runs; production reads spec.vclusterSicherung.aktiv from the Cell manifest (spec 11).
variable "vcluster_sicherung_aktiv_override" {
  type        = bool
  default     = null
  description = "Test-only override for spec.vclusterSicherung.aktiv; null reads the Cell manifest (default off)."
}
