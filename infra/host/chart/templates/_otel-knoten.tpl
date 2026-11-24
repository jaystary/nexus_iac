{{- /* Configuration of the pod log reader otel-knoten (vorlagen/addons/observability/pod-logs.yaml): one text for the
     ConfigMap and for the hash that restarts the reader, because it names the Cell and its Factory. */ -}}
{{- define "cell-host.otel-knoten" -}}
receivers:
  filelog:
    include:
      - /var/log/pods/stellwerk_*/*/*.log
      - /var/log/pods/zentrale_*/*/*.log
      - /var/log/pods/fab-{{ .Values.installation.factory }}_*/*/*.log
      - /var/log/pods/bau-ci_*/*/*.log
      - /var/log/pods/argocd_*/*/*.log
      - /var/log/pods/spire_*/*/*.log
    start_at: end
    include_file_name: false
    include_file_path: true
    poll_interval: 1s
    max_log_size: 16KiB
    operators:
      - type: container
        format: containerd
        add_metadata_from_filepath: true
processors:
  memory_limiter:
    check_interval: 1s
    limit_mib: 160
    spike_limit_mib: 32
  k8sattributes:
    auth_type: serviceAccount
    filter: {node_from_env_var: K8S_NODE_NAME}
    pod_association:
      - sources: [{from: resource_attribute, name: k8s.pod.uid}]
    extract:
      metadata: []
      labels:
        - {tag_name: factory, key: fabrik.example.org/factory, from: pod}
        - {tag_name: cell, key: fabrik.example.org/installation, from: pod}
        - {tag_name: stream, key: fabrik.example.org/stream, from: pod}
        - {tag_name: task.id, key: fabrik.example.org/task, from: pod}
        - {tag_name: agent, key: fabrik.example.org/agent, from: pod}
        - {tag_name: ticket, key: fabrik.example.org/ticket, from: pod}
        - {tag_name: lauf, key: fabrik.example.org/lauf, from: pod}
  resource/cell:
    attributes:
      - {key: cell, value: {{ .Values.installation.name }}, action: insert}
  transform/schema:
    error_mode: propagate
    log_statements:
      - 'keep_keys(resource.attributes, ["factory", "cell", "stream", "task.id", "agent", "ticket", "lauf", "k8s.namespace.name", "k8s.pod.name", "k8s.container.name"])'
      - 'keep_keys(log.attributes, ["log.iostream"])'
  batch:
    send_batch_size: 256
    send_batch_max_size: 256
    timeout: 1s
exporters:
  otlp_http/logs:
    endpoint: https://otel-logs.observability.svc.cluster.local:4318
    tls:
      ca_file: /run/observability-ca/ca.crt
      cert_file: /run/otel-knoten-client/tls.crt
      key_file: /run/otel-knoten-client/tls.key
      min_version: "1.3"
      reload_interval: 1h
    timeout: 5s
    retry_on_failure: {enabled: true, initial_interval: 1s, max_interval: 30s, max_elapsed_time: 300s}
    sending_queue: {enabled: true, queue_size: 50}
service:
  telemetry:
    logs: {level: error, encoding: json}
    metrics: {level: none}
  pipelines:
    logs:
      receivers: [filelog]
      processors: [memory_limiter, k8sattributes, resource/cell, transform/schema, batch]
      exporters: [otlp_http/logs]
{{- end }}
