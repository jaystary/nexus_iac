# Prometheus-compatible query base of Mimir in the observability stack (docs/SPEC.md 4.10).
output "metrics_query_url" {
  description = "Prometheus-compatible query base URL of Mimir (HTTPS with observability-ca; multitenancy_enabled is false, so no X-Scope-OrgID header is required)."
  value       = local.standalone ? "https://mimir.observability.svc.cluster.local:9009/prometheus" : null
}
