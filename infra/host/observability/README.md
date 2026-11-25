# Observability chart (`infra/host/observability`)

Metrics and alerting rules of one installation, delivered as an OCI Helm chart (`paket/observability`) and synced by Argo CD (`Application observability` of `infra/host/chart`).

## Components

- **OTel Collector (`otel-collector`, 0.164.0):** scrapes Mimir, itself, `kube-state-metrics`, direct kubelet cAdvisor (`:10250/metrics/cadvisor`), host Kubernetes API server `EndpointSlice` targets (`default/kubernetes` `:443/metrics`), Argo CD application controller (`argocd-application-controller-metrics.argocd.svc.cluster.local:8082`), and AWS VPC CNI `aws-node` pods (`:61678/metrics` in `kube-system`), keeps strictly the required ceiling-alert and controller-metering metric families and labels, and remote-writes to Mimir over TLS 1.3 (`https://mimir.observability.svc.cluster.local:9009/api/v1/push`) with `translation_strategy: UnderscoreEscapingWithoutSuffixes` so counter names without `_total` (such as `awscni_no_available_ip_addresses`) are preserved verbatim.
- **kube-state-metrics (`kube-state-metrics`, v2.20.0):** single hardened Deployment (`restricted` PodSecurity, non-root UID 65534, read-only root filesystem, `20m` CPU / `64Mi` memory requests *(proposal)*) watching only `namespaces`, `nodes`, and `pods` (`--resources=namespaces,nodes,pods`) with `--metric-labels-allowlist` parameterized by `labelPrefix` (`namespaces=[<labelPrefix>/{stream,pool,lifecycle}]`, `nodes=[<labelPrefix>/pool,karpenter.sh/nodepool]`, `pods=[app.kubernetes.io/name,<labelPrefix>/task,vcluster.loft.sh/managed-by]`).
- **Grafana Mimir (`mimir`, 3.2.4):** monolithic mode (`target: all`) on a `gp3-retain` PVC (`mimir-data`) with `multitenancy_enabled: false`, TLS 1.3 via `observability-ca` on TCP 9009, and the ruler enabled (`ruler.enable_api: true`, `ruler.ring.kvstore.store: inmemory`, `ruler_storage.backend: filesystem` on `/var/lib/observability/rules`).
- **Grafana Alloy (`alloy`, v1.22.0):** runs `mimir.rules.kubernetes` with read-only RBAC (`namespaces` and `monitoring.coreos.com/prometheusrules`: `get`, `list`, `watch`) and `rule_selector` matching `app.kubernetes.io/part-of=workspace-layer` to sync workspace-layer `PrometheusRule` objects into Mimir's ruler (`/prometheus/config/v1/rules`).

Grafana, Loki, Tempo, dashboards, and pod-log shipping are removed because neither `docs/SPEC.md` nor the workspace layer's host contract names them.

## Scrape sources and RBAC

| Source | Target | Kept metrics | RBAC | Egress policy |
|---|---|---|---|---|
| `kube-state-metrics` | `kube-state-metrics.observability.svc.cluster.local:8080` | `kube_pod_labels`, `kube_pod_info`, `kube_pod_container_resource_requests`, `kube_pod_container_resource_limits`, `kube_node_status_allocatable`, `kube_node_labels`, `kube_namespace_labels` | `ClusterRole/observability-kube-state-metrics`: `namespaces`, `nodes`, `pods` (`get, list, watch`) | `NetworkPolicy/collector-backends` TCP 8080; `CiliumNetworkPolicy/kube-state-metrics-api` `kube-apiserver` TCP 443 |
| `kubelet-cadvisor` | `role: node` (`https://<node-ip>:10250/metrics/cadvisor`) | `container_memory_working_set_bytes`, `container_cpu_usage_seconds_total` (`namespace != ""`, `container != ""`, `container != "POD"`) | `ClusterRole/observability-otel-collector`: `nodes` (`get, list, watch`), `nodes/metrics` (`get`; no `nodes/proxy`) | `CiliumNetworkPolicy/otel-collector-host-egress` `host`, `remote-node` TCP 10250 |
| `kubernetes-apiserver` | `role: endpointslice` (`default/kubernetes` `https`) | `apiserver_watch_cache_read_wait_seconds_{bucket,sum,count}` | `ClusterRole/observability-otel-collector`: `nonResourceURLs: ["/metrics"]` (`get`); `Role` in `default`: `endpointslices`, `services`, `pods` (`get, list, watch`) | `CiliumNetworkPolicy/otel-collector-host-egress` `kube-apiserver` TCP 443 |
| `argocd-controller` | `argocd-application-controller-metrics.argocd.svc.cluster.local:8082` | `argocd_app_reconcile_{bucket,sum,count}` (`namespace="argocd"`) | none | `NetworkPolicy/collector-backends` -> `argocd/argocd-application-controller` TCP 8082 (paired with `argocd-default-deny-ingress` + `argocd-application-controller-ingress` in `infra/cell-addons/main.tf`) |
| `aws-vpc-cni` | `role: pod` in `kube-system` (`k8s-app=aws-node`, `Running`, container `aws-node`, `:61678/metrics`, relabeled `node`) | `awscni_assigned_ip_addresses`, `awscni_ip_max`, `awscni_no_available_ip_addresses`, `awscni_total_ip_addresses`, `awscni_total_ipv4_prefixes`, `awscni_aws_api_error_count` (`nexus-workspaces` `c1d4875`) | `Role` in `kube-system`: `pods` (`get, list, watch`) | `CiliumNetworkPolicy/otel-collector-host-egress` `host`, `remote-node` TCP 61678 |

`CiliumNetworkPolicy` is used for `kube-apiserver`, `host`, and `remote-node` egress (`otel-collector-host-egress`, `kube-state-metrics-api`, `alloy-api`, and `otel-node-host-egress` in `infra/host/chart/vorlagen/observability/metering.yaml`) because Cilium's default `policy-cidr-match-mode` does not match cluster node IPs (`hostNetwork` pods such as `aws-node` or kubelet `:10250`) through plain Kubernetes `NetworkPolicy` `ipBlock` rules.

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

- `python3 infra/host/observability/render_test.py` (run by `make pre-ci`) verifies least-privilege RBAC (every `ClusterRoleBinding` and `RoleBinding` references an actual role rendered in the matching scope, no `secrets`, no wildcards, no `nodes/proxy`, with planted fault cases), `NetworkPolicy` and `CiliumNetworkPolicy` scoping (including `otel-node-host-egress` and decoded Argo CD ingress policies in `infra/cell-addons/main.tf` with planted fault cases), Mimir ruler and `alertReceiver` scoping, Alloy `mimir.rules.kubernetes`, `labelPrefix` and runtime negative gates, `second-values.yaml` rendering with zero `nordwind` references, image pin alignment with `infra/spiegel/images.txt`, and that zero Grafana, Loki, Tempo, or dashboard objects render.
- `python3 tools/ausrollen/otelcol_validate.py` and `tools/ausrollen/otelcol_validate_test.py` (run by `make pre-ci`) validate every rendered collector configuration (`otel-collector` from `infra/host/observability` and `otel-node` from `infra/host/chart`, for `nordwind`, `core-values.yaml`, and `second-values.yaml`) directly against the pinned native `otelcol-contrib` `0.164.0` binary (`tools/toolchain/versions.json`, held in version lockstep with `infra/spiegel/images.txt` by `tools/toolchain/fetch_test.py`), including negative regression checks for invalid OTTL statements, `k8sattributes/stream`, and scrape configs.
