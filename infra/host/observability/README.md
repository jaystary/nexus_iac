# Observability chart (`infra/host/observability`)

Metrics and alerting rules of one installation, delivered as an OCI Helm chart (`paket/observability`) and synced by Argo CD (`Application observability` of `infra/host/chart`).

## Components

- **OTel Collector (`otel-collector`, 0.164.0):** scrapes Mimir and itself and remote-writes metrics to Mimir over TLS 1.3 (`https://mimir.observability.svc.cluster.local:9009/api/v1/push`).
- **Grafana Mimir (`mimir`, 3.2.4):** monolithic mode (`target: all`) on a `gp3-retain` PVC (`mimir-data`) with `multitenancy_enabled: false`, TLS 1.3 via `observability-ca` on TCP 9009, and the ruler enabled (`ruler.enable_api: true`, `ruler.ring.kvstore.store: inmemory`, `ruler_storage.backend: filesystem` on `/var/lib/observability/rules`).
- **Grafana Alloy (`alloy`, v1.22.0):** runs `mimir.rules.kubernetes` with read-only RBAC (`namespaces` and `monitoring.coreos.com/prometheusrules`: `get`, `list`, `watch`) and `rule_selector` matching `app.kubernetes.io/part-of=workspace-layer` to sync workspace-layer `PrometheusRule` objects into Mimir's ruler (`/prometheus/config/v1/rules`).

Grafana, Loki, Tempo, dashboards, and pod-log shipping are removed because neither `docs/SPEC.md` nor the workspace layer's host contract names them.

## Query base and tenant header

- **Query base (`metrics_query_url` output of `infra/cell-addons`):** `https://mimir.observability.svc.cluster.local:9009/prometheus`
- **Instant query endpoint:** `<metrics_query_url>/api/v1/query`
- **Active ruler groups endpoint:** `<metrics_query_url>/api/v1/rules`
- **Ruler config API (used by Alloy):** `<metrics_query_url>/config/v1/rules`
- **Tenant header:** `multitenancy_enabled` is `false`, so Mimir assigns requests to the `anonymous` tenant (`-auth.no-auth-tenant`) and no `X-Scope-OrgID` header is required (Mimir 3.2.4 HTTP API documentation: <https://grafana.com/docs/mimir/latest/references/http-api/>).
- **TLS:** Mimir serves TLS 1.3 signed by `observability-ca`. Clients verify against that CA certificate; `mimir-clients` NetworkPolicy opens TCP 9009 strictly to `otel-collector`, `alloy`, and `controllerNamespace` (from `spec.workspaces.controller.namespace`, default `workspace-controller`), and `metering.yaml` opens TCP 9009 to `otel-node`.

## Alert receiver

Set `spec.observability.alertReceiver` in the installation manifest to forward firing alerts via Mimir's `limits.ruler_alertmanager_client_config.alertmanager_url`. Empty by default (no outbound alert delivery, Mimir egress stays denied).

- `http://` sets `tls_enabled: false`.
- `https://<svc>.observability.svc` and `https://<svc>.observability.svc.cluster.local` set `tls_ca_path: /run/observability-tls/ca.crt`.
- Other `https://` URLs verify against the container's system CA roots (custom CA bundle input is a follow-up).
- An in-cluster `<svc>.<ns>.svc` or `<svc>.<ns>.svc.cluster.local` receiver also requires `spec.observability.alertReceiverTargetPort` (the backend pod's TCP port, because NetworkPolicy evaluates egress after Service DNAT rather than against the URL's Service port); NetworkPolicy scopes egress strictly to `<ns>` on that target port.
- External receivers forbid `alertReceiverTargetPort` and scope egress to `0.0.0.0/0` excluding `169.254.0.0/16`, `vpcCidr`, and `serviceCidr` on the receiver URL's TCP port.

## Offline test

`python3 infra/host/observability/render_test.py` (run by `make pre-ci`) verifies Mimir ruler configuration, Alloy `mimir.rules.kubernetes` and least-privilege RBAC, `alertReceiver` rendering and NetworkPolicy scoping, `controllerNamespace` NetworkPolicy, image pin alignment with `infra/spiegel/images.txt`, and that zero Grafana, Loki, Tempo, or dashboard objects render.
