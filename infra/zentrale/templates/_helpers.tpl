{{- define "zentrale.labels" -}}
fabrik.example.org/factory: {{ required "factory is required" .Values.factory | quote }}
fabrik.example.org/stream: {{ required "stream is required" .Values.stream | quote }}
fabrik.example.org/task: {{ required "task is required" .Values.task | quote }}
fabrik.example.org/agent: {{ required "agent is required" .Values.agent | quote }}
{{- end -}}
{{- /* The pod that holds forgejo-data chooses and tolerates the data pool; without one it runs where the base runs. */ -}}
{{- define "zentrale.datenPool" -}}
{{- with .Values.datenPool -}}
nodeSelector: {fabrik.example.org/node-pool: {{ . | quote }}}
tolerations:
  - {key: fabrik.example.org/node-pool, operator: Equal, value: {{ . | quote }}, effect: NoSchedule}
{{- else -}}
nodeSelector: {{ include "zentrale.basis" . }}
{{- end -}}
{{- end -}}
{{- /* The base runs on the managed node group system-ondemand, never on a node of a Stream (docs/SPEC.md 4.1). */ -}}
{{- define "zentrale.basis" -}}
{eks.amazonaws.com/nodegroup: system-ondemand}
{{- end -}}
{{- define "zentrale.image" -}}
{{- $registry := required "registry is required" .root.Values.registry -}}
{{- /* The installation's registry base: the ECR host, then its own path (spec.registry.pfad) if it has one. */ -}}
{{- if not (regexMatch "^[0-9]{12}\\.dkr\\.ecr\\.eu-central-1\\.amazonaws\\.com(/[a-z0-9]+([._-][a-z0-9]+)*)*$" $registry) -}}
{{- fail "registry must be an eu-central-1 ECR registry, optionally with a path" -}}
{{- end -}}
{{- if not (regexMatch "@sha256:[0-9a-f]{64}$" .image) -}}
{{- fail "image must be pinned by digest" -}}
{{- end -}}
{{- printf "%s/spiegel/%s" $registry .image -}}
{{- end -}}
{{- define "zentrale.keycloakURL" -}}
https://keycloak.{{ .Release.Namespace }}.svc.cluster.local:8443
{{- end -}}
{{- define "zentrale.forgejoURL" -}}
https://forgejo.{{ .Release.Namespace }}.svc.cluster.local:8444
{{- end -}}
