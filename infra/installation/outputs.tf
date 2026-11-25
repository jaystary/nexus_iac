output "installation_yaml" {
  description = "Rendered workspaces/v1 installation.yaml for the declaration repository (SPEC.md section 5)."
  value       = yamlencode(local.installation_doc)
}
