# The Streams whose groups ../main.tf writes: the union of spec.identity.streams and the Stream namespaces the unit reads.
# A listed Stream keeps its groups however little the read returns, so a fresh installation or a short read plans no
# destroy; a Stream declared only by pull request gets its groups from its namespace. streams.tftest.hcl checks it offline.

variable "listed" {
  description = "spec.identity.streams of the manifest."
  type        = list(string)
  default     = []
}

variable "namespaces" {
  description = "The objects of the read of namespaces labelled <label_prefix>/stream and <label_prefix>/installation."
  type        = any
  default     = []
}

variable "label_prefix" {
  description = "spec.workspaces.labelPrefix."
  type        = string
}

locals {
  label = "${var.label_prefix}/stream"
  # Delivery's own rule (the layer's SPEC rule A1): the namespace is stream-<name> and <name> is the Stream file's name.
  found    = try([for ns in var.namespaces : { name = try(ns.metadata.name, ""), stream = try(ns.metadata.labels[local.label], "") }], [])
  declared = [for n in local.found : n.stream if can(regex("^[a-z]([a-z0-9-]{0,33}[a-z0-9])?$", n.stream)) && n.name == "stream-${n.stream}"]
}

output "streams" {
  description = "The Stream names, listed or declared."
  value       = setunion(toset(var.listed), toset(local.declared))
}
