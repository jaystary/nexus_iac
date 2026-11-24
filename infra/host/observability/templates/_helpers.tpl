{{- define "obs.labels" -}}
fabrik.example.org/factory: pilot
fabrik.example.org/installation: {{ .Values.installation | required "installation is the name of the installation" }}
fabrik.example.org/stream: plattform
fabrik.example.org/task: {{ .Values.task | quote }}
fabrik.example.org/agent: bootstrap
{{- end -}}
{{- define "obs.name" -}}
{{- if eq . "collector" -}}otel-collector{{- else -}}{{ . }}{{- end -}}
{{- end -}}
{{- /* EKS gives kube-dns the base address of the Service CIDR plus 10 (Spec 04); runtime.py check compares it with the live Service. */ -}}
{{- define "obs.dnsServiceIP" -}}
{{- $octets := splitList "." (first (splitList "/" .)) -}}
{{- printf "%s.%s.%s.%d" (index $octets 0) (index $octets 1) (index $octets 2) (add (index $octets 3) 10) -}}
{{- end -}}
{{- define "obs.gate" -}}
{{- if ne .Release.Namespace "observability" -}}
{{- fail "observability requires its fixed private namespace" -}}
{{- end -}}
{{- $pins := .Files.Get "upstream.json" | fromJson -}}
{{- if .Values.enableRuntime -}}
{{- if empty .Values.hookdHostNamespace -}}
{{- fail "observability runtime requires protected actual Hookd host placement" -}}
{{- end -}}
{{- if empty .Values.serviceCidr -}}
{{- fail "observability runtime requires the Cell's Service CIDR" -}}
{{- end -}}
{{- if or (ne $pins.adoption_decision.status "approved") (empty $pins.image_evidence) -}}
{{- fail "observability runtime lacks committed adoption and native image evidence" -}}
{{- end -}}
{{- end -}}
{{- if and .Values.bauLanes .Values.bauLanes.enabled -}}
{{- if not .Values.enableRuntime -}}
{{- fail "bauLanes requires enableRuntime=true" -}}
{{- end -}}
{{- $bauPort := int (.Values.bauLanes.port | default 4319) -}}
{{- if or (eq $bauPort 4318) (eq $bauPort 8888) -}}
{{- fail "bauLanes.port must not collide with hookd OTLP port 4318 or collector metrics port 8888" -}}
{{- end -}}
{{- end -}}
{{- end -}}
