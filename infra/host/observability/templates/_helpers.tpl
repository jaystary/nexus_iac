{{- define "obs.labels" -}}
fabrik.example.org/factory: {{ .Values.factory | required "factory is the name the installation manifest gives in spec.factory" }}
fabrik.example.org/installation: {{ .Values.installation | required "installation is the name of the installation" }}
fabrik.example.org/stream: plattform
fabrik.example.org/task: {{ .Values.task | quote }}
fabrik.example.org/agent: bootstrap
{{- end -}}
{{- define "obs.name" -}}
{{- if eq . "collector" -}}otel-collector{{- else -}}{{ . }}{{- end -}}
{{- end -}}
{{- /* Hostname (without port or path) of an http:// or https:// URL. */ -}}
{{- define "obs.urlHost" -}}
{{- $rest := trimPrefix "https://" (trimPrefix "http://" .) -}}
{{- $hostport := first (splitList "/" $rest) -}}
{{- first (splitList ":" $hostport) -}}
{{- end -}}
{{- /* True when an http:// or https:// URL targets an in-cluster *.svc or *.svc.cluster.local host. */ -}}
{{- define "obs.isSvcHost" -}}
{{- $host := include "obs.urlHost" . -}}
{{- if or (hasSuffix ".svc" $host) (hasSuffix ".svc.cluster.local" $host) -}}true{{- end -}}
{{- end -}}
{{- /* Kubernetes namespace when an http:// or https:// URL targets <svc>.<ns>.svc[.cluster.local], else empty. */ -}}
{{- define "obs.svcNamespace" -}}
{{- $host := include "obs.urlHost" . -}}
{{- $parts := splitList "." $host -}}
{{- if and (eq (len $parts) 5) (eq (index $parts 2) "svc") (eq (index $parts 3) "cluster") (eq (index $parts 4) "local") -}}
{{- index $parts 1 -}}
{{- else if and (eq (len $parts) 3) (eq (index $parts 2) "svc") -}}
{{- index $parts 1 -}}
{{- end -}}
{{- end -}}
{{- /* TCP port of an http:// or https:// URL (explicit :port, else 443 for https, 80 for http). */ -}}
{{- define "obs.urlPort" -}}
{{- $isHttps := hasPrefix "https://" . -}}
{{- $rest := trimPrefix "https://" (trimPrefix "http://" .) -}}
{{- $hostport := first (splitList "/" $rest) -}}
{{- $port := ternary 443 80 $isHttps -}}
{{- if contains ":" $hostport -}}
{{- $port = int (last (splitList ":" $hostport)) -}}
{{- end -}}
{{- if or (lt $port 1) (gt $port 65535) -}}
{{- fail (printf "alertReceiver port %d out of range 1..65535" $port) -}}
{{- end -}}
{{- $port -}}
{{- end -}}
{{- define "obs.gate" -}}
{{- if ne .Release.Namespace "observability" -}}
{{- fail "observability requires its fixed private namespace" -}}
{{- end -}}
{{- $hasTargetPort := not (kindIs "invalid" .Values.alertReceiverTargetPort) -}}
{{- if $hasTargetPort -}}
{{- $tp := int .Values.alertReceiverTargetPort -}}
{{- if or (lt $tp 1) (gt $tp 65535) -}}
{{- fail (printf "alertReceiverTargetPort %d out of range 1..65535" $tp) -}}
{{- end -}}
{{- end -}}
{{- if .Values.alertReceiver -}}
{{- $isSvc := include "obs.isSvcHost" .Values.alertReceiver -}}
{{- $svcNs := include "obs.svcNamespace" .Values.alertReceiver -}}
{{- if $isSvc -}}
{{- if empty $svcNs -}}
{{- fail "in-cluster alertReceiver must target <service>.<namespace>.svc or <service>.<namespace>.svc.cluster.local" -}}
{{- end -}}
{{- if not $hasTargetPort -}}
{{- fail "in-cluster *.svc alertReceiver requires explicit alertReceiverTargetPort (the backend pod target port for NetworkPolicy egress)" -}}
{{- end -}}
{{- else if $hasTargetPort -}}
{{- fail "alertReceiverTargetPort is only valid when alertReceiver targets an in-cluster *.svc Service" -}}
{{- end -}}
{{- else if $hasTargetPort -}}
{{- fail "alertReceiverTargetPort requires an in-cluster *.svc alertReceiver" -}}
{{- end -}}
{{- $pins := .Files.Get "upstream.json" | fromJson -}}
{{- if .Values.enableRuntime -}}
{{- if empty .Values.serviceCidr -}}
{{- fail "observability runtime requires the installation's Service CIDR" -}}
{{- end -}}
{{- if empty .Values.vpcCidr -}}
{{- fail "observability runtime requires the installation's VPC CIDR" -}}
{{- end -}}
{{- if empty .Values.kubeDns -}}
{{- fail "observability runtime requires the installation's kube-dns Service IP" -}}
{{- end -}}
{{- if or (ne $pins.adoption_decision.status "approved") (empty $pins.image_evidence) -}}
{{- fail "observability runtime lacks committed adoption and native image evidence" -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- /* With the base on the system nodes, never on a node of a Stream (docs/SPEC.md 4.1). */ -}}
{{- define "obs.basis" -}}
eks.amazonaws.com/nodegroup: system-ondemand
{{- end -}}
