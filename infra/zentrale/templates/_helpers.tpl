{{- define "zentrale.labels" -}}
fabrik.example.org/factory: {{ required "factory is required" .Values.factory | quote }}
fabrik.example.org/stream: {{ required "stream is required" .Values.stream | quote }}
fabrik.example.org/task: {{ required "task is required" .Values.task | quote }}
fabrik.example.org/agent: {{ required "agent is required" .Values.agent | quote }}
{{- end -}}
{{- /* Spec 10 "Forgejo und PostgreSQL auf dem Datenknoten": the pods that hold forgejo-data or the database choose and tolerate the pool. */ -}}
{{- define "zentrale.datenPool" -}}
{{- with .Values.datenPool -}}
nodeSelector: {fabrik.example.org/node-pool: {{ . | quote }}}
tolerations:
  - {key: fabrik.example.org/node-pool, operator: Equal, value: {{ . | quote }}, effect: NoSchedule}
{{- end -}}
{{- end -}}
{{- define "zentrale.image" -}}
{{- $registry := required "registry is required" .root.Values.registry -}}
{{- if not (regexMatch "^[0-9]{12}\\.dkr\\.ecr\\.eu-central-1\\.amazonaws\\.com$" $registry) -}}
{{- fail "registry must be an eu-central-1 ECR registry" -}}
{{- end -}}
{{- if not (regexMatch "@sha256:[0-9a-f]{64}$" .image) -}}
{{- fail "image must be pinned by digest" -}}
{{- end -}}
{{- printf "%s/spiegel/%s" $registry .image -}}
{{- end -}}
{{- define "zentrale.bootstrapHook" -}}
helm.sh/hook: pre-install
helm.sh/hook-weight: {{ . | quote }}
{{- /* A failed Job stays for its log; the next install removes it first. */}}
helm.sh/hook-delete-policy: before-hook-creation,hook-succeeded
{{- end -}}
{{- define "zentrale.keycloakURL" -}}
https://keycloak.{{ .Release.Namespace }}.svc.cluster.local:8443
{{- end -}}
{{- define "zentrale.forgejoURL" -}}
https://forgejo.{{ .Release.Namespace }}.svc.cluster.local:8444
{{- end -}}
{{- define "zentrale.mapperName" -}}
{{- $mapper := .Values.keycloakMapper -}}
{{- if $mapper.jarBase64 -}}
{{- if or (ne .Values.images.keycloak "quay.io/keycloak/keycloak:26.8.1@sha256:79c623a22abacf3fe6c00a5fb30f5b7843d717b234033b80995891c06116d244") (ne (sha256sum (b64dec $mapper.jarBase64)) $mapper.sha256) (ne (b64enc (b64dec $mapper.jarBase64)) $mapper.jarBase64) -}}
{{- fail "mapper requires the verified Keycloak 26.8.1 JAR and exact decoded SHA-256" -}}
{{- end -}}
{{- printf "keycloak-delegation-%s" $mapper.sha256 -}}
{{- end -}}
{{- end -}}
{{- /* Spec 11 "Keine gebundenen Namen" (E23.342): the SQL files as the release's Factory applies them, as JSON by path. They name
       the Factory sqlFactory; each name of it below becomes the release Factory's, only as a whole word, the rule of
       sql/zuordnung.sh (RE2's \b is ASCII: a letter, digit or _ ends the match). With the release Factory sqlFactory every byte
       stays. art "eventLog": sql/workflow_events.sql and sql/rechte.sql, the schema and the context database; art "systeme":
       systeme.sql, the Systeme database. Called with dict "root" and "art". */ -}}
{{- define "zentrale.sqlDateien" -}}
{{- $from := .root.Values.sqlFactory }}
{{- $to := .root.Values.factory }}
{{- $files := .root.Values.systeme.sql }}
{{- $pairs := dict (printf "factory_%s_systeme" $from) (printf "factory_%s_systeme" $to) }}
{{- if eq .art "eventLog" }}
{{- $files = dict "workflow_events.sql" (.root.Files.Get "sql/workflow_events.sql") "rechte.sql" (.root.Files.Get "sql/rechte.sql") }}
{{- $pairs = dict (replace "-" "_" $from) (replace "-" "_" $to) (printf "factory_%s_context" $from) (printf "factory_%s_context" $to) }}
{{- end }}
{{- $out := dict }}
{{- range $rel, $text := $files }}
{{- $mapped := $text }}
{{- range $old, $new := $pairs }}
{{- if ne $old $new }}
{{- if regexMatch (printf `\b%s\b` (regexQuoteMeta $new)) $mapped }}{{ fail (printf "%s already names %s, the name its Factory's would map to" $rel $new) }}{{- end }}
{{- $mapped = regexReplaceAll (printf `\b%s\b` (regexQuoteMeta $old)) $mapped $new }}
{{- end }}
{{- end }}
{{- $_ := set $out $rel $mapped }}
{{- end }}
{{- toJson $out -}}
{{- end -}}
{{- /* Spec 51 E21.32 (E23.322): the files of systeme.sql in two immutable ConfigMaps, the matrix under tests/ in <name>-tests and
       every other file in <name>, since the API server takes no object above 1 MiB. Called with dict "root" and "name". */ -}}
{{- define "zentrale.systemeSQL" -}}
{{- range $suffix := list "" "-tests" }}
---
apiVersion: v1
kind: ConfigMap
metadata:
  name: {{ $.name }}{{ $suffix }}
  labels:
    {{- include "zentrale.labels" $.root | nindent 4 }}
immutable: true
data:
  {{- range $rel, $content := include "zentrale.sqlDateien" (dict "root" $.root "art" "systeme") | fromJson }}
  {{- if eq (hasPrefix "tests/" $rel) (eq $suffix "-tests") }}
  {{ $rel | replace "/" "__" }}: {{ $content | quote }}
  {{- end }}
  {{- end }}
{{- end }}
{{- end -}}
{{- /* The volume sql of each Job that reads those files: both ConfigMaps as one tree under the files' paths, read-only; schema/
       and tests/ side by side again, the matrix includes ../schema/<file>.sql. Called with dict "root" and "name". */ -}}
{{- define "zentrale.systemeSQLVolume" -}}
- name: sql
  projected:
    defaultMode: 0444
    sources:
      {{- range $suffix := list "" "-tests" }}
      - configMap:
          name: {{ $.name }}{{ $suffix }}
          items:
            {{- range $rel, $_ := $.root.Values.systeme.sql }}
            {{- if eq (hasPrefix "tests/" $rel) (eq $suffix "-tests") }}
            - {key: {{ $rel | replace "/" "__" | quote }}, path: {{ $rel | quote }}}
            {{- end }}
            {{- end }}
      {{- end }}
{{- end -}}
