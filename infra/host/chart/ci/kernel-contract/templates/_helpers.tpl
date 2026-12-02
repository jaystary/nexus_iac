{{- /* Feature: N56b. The labels of the chart's objects, and the selector of the node's pods. */ -}}
{{- define "nexus-kernel.selector" -}}
app.kubernetes.io/name: nexus-kernel
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/component: node
{{- end -}}

{{- define "nexus-kernel.labels" -}}
app.kubernetes.io/name: nexus-kernel
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}

{{- /* Feature: N56b (#249). Largest JSON-quoted single ConfigMap entry and raw byte size of each
binaryData part when the input exceeds it (128 KiB: base64 <= ~171 KiB, keeping every rendered
ConfigMap well under both Kubernetes' 1 MiB object limit and its 256 KiB metadata.annotations
ceiling for client-side apply) *(Vorschlag)*. */ -}}
{{- define "nexus-kernel.input-chunk" -}}131072{{- end -}}

{{- /* The node input the ConfigMap holds: the file of the values, or the rendered one.
Feature: N59a. Neither signs with, nor trusts, an example key of key-stand-in: anyone can derive
it from its id. */ -}}
{{- define "nexus-kernel.input-file" -}}
{{- /* Not `default`: it would render the input of the values, and require them, beside a file. */ -}}
{{- $file := .Values.input -}}
{{- $inst := .Values.installation | default dict -}}
{{- if not (kindIs "map" $inst) -}}
{{- fail "installation must be a mapping" -}}
{{- end -}}
{{- if and $file (or (dig "trustDomain" "" $inst) (dig "factory" "" $inst)) -}}
{{- fail "input: a file of the node input stands beside no installation.trustDomain or installation.factory, whose input the chart renders (#215)" -}}
{{- end -}}
{{- if hasKey $inst "generation" -}}
{{- $valGen := index $inst "generation" -}}
{{- if not (kindIs "invalid" $valGen) -}}
{{- if not (kindIs "string" $valGen) -}}
{{- fail (printf "installation.generation must be a string (got %T)" $valGen) -}}
{{- end -}}
{{- if and $file (ne $valGen "") -}}
{{- fail "input: a file of the node input stands beside no installation.generation, whose input the chart renders" -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- if hasKey $inst "requireSignedAuthorityApprovals" -}}
{{- $valRsaa := index $inst "requireSignedAuthorityApprovals" -}}
{{- if and $file (not (kindIs "invalid" $valRsaa)) -}}
{{- fail "input: a file of the node input stands beside no installation.requireSignedAuthorityApprovals, whose input the chart renders" -}}
{{- end -}}
{{- end -}}
{{- if not $file -}}
{{- $file = include "nexus-kernel.input" . -}}
{{- end -}}
{{- $in := fromJson $file -}}
{{- $ids := list (dig "key_service" "key" "" $in) -}}
{{- range (dig "keys" "list" "keys" list $in) -}}
{{- $ids = append $ids (dig "id" "" .) -}}
{{- end -}}
{{- range $ids -}}
{{- if hasPrefix "example-" (toString .) -}}
{{- fail (printf "the key %s is an example key, which anyone can derive from its id: never a key of an installation" .) -}}
{{- end -}}
{{- end -}}
{{- /* Feature: N60. Found in review: the schema holds only the values, so a file is held here to
the same two forms; the endpoint beside `region` is only for an input a test writes. */ -}}
{{- $ks := dig "key_service" dict $in -}}
{{- if hasKey $ks "region" -}}
{{- if or (hasKey $ks "endpoint") (not (dig "service_key" "" $ks)) (not (dig "roots" "" $ks)) -}}
{{- fail "key_service of the input: the key management service names region, service_key and roots, and no endpoint" -}}
{{- end -}}
{{- else if or (hasKey $ks "service_key") (hasKey $ks "roots") -}}
{{- fail "key_service of the input: the stand-in names endpoint and key only" -}}
{{- end -}}
{{- /* Feature: N61. Enforce attested installation_typ matches installation.typ (default "prod")
and stays within the allowed installation types, even when --set-file input=... is supplied. */ -}}
{{- $allowedTyps := list "prod" "bau" "exp" -}}
{{- $wantTyp := dig "typ" "prod" $inst -}}
{{- if or (not (kindIs "string" $wantTyp)) (not (has $wantTyp $allowedTyps)) -}}
{{- fail (printf "installation.typ %v is invalid: expected one of prod, bau, exp" $wantTyp) -}}
{{- end -}}
{{- $fileTyp := dig "installation_typ" "prod" $in -}}
{{- if or (not (kindIs "string" $fileTyp)) (not (has $fileTyp $allowedTyps)) -}}
{{- fail (printf "installation_typ of the input (%v) is invalid: expected one of prod, bau, exp" $fileTyp) -}}
{{- end -}}
{{- if ne $fileTyp $wantTyp -}}
{{- fail (printf "installation_typ of the input (%s) does not match installation.typ (%s)" $fileTyp $wantTyp) -}}
{{- end -}}
{{- /* Feature: N60 (#338), N11c (#319). Refuse plain-HTTP stand-in signer and absent
subject_hmac_keys when installation.typ=prod, covering both rendered values and --set-file input. */ -}}
{{- if and (eq $wantTyp "prod") (hasKey $in "key_service") (not (hasKey $ks "region")) -}}
{{- fail "key_service of the input: installation.typ=prod refuses the plain-HTTP stand-in signer (requires region, service_key and roots)" -}}
{{- end -}}
{{- if and (eq $wantTyp "prod") (not (dig "subject_hmac_keys" "" $in)) -}}
{{- fail "installation.typ=prod requires subject_hmac_keys (secrets.subjectHmacKeys)" -}}
{{- end -}}
{{- $clockMode := dig "clockMode" "system" $inst -}}
{{- if not (has $clockMode (list "system" "sim")) -}}
{{- fail (printf "installation.clockMode %q is invalid: expected system or sim" $clockMode) -}}
{{- end -}}
{{- if and (eq $clockMode "sim") (eq $wantTyp "prod") -}}
{{- fail "installation.clockMode=sim is forbidden when installation.typ=prod" -}}
{{- end -}}
{{- /* Feature: N56c (nexus_iac#175). Fail-closed prod wall: refuse a generation-namespaced
journal origin on prod (or omitted typ) and refuse gen-0000 on any tier, covering both rendered
values and --set-file input=... (non-empty installation.generation is already validated in
_input.tpl and refused beside input above). Anchored to /journal/gen-NNNN$ so a schema-valid
Factory named gen-0000 retains its un-namespaced origin <td>/gen-0000/journal. */ -}}
{{- $inOrigin := toString (dig "origin" "" $in) -}}
{{- if regexMatch "/journal/gen-0000$" $inOrigin -}}
{{- fail "origin of the input: gen-0000 is not a valid generation" -}}
{{- end -}}
{{- if and (not (has $wantTyp (list "bau" "exp"))) (regexMatch "/journal/gen-[0-9]{4}$" $inOrigin) -}}
{{- fail "origin of the input: generation-namespaced origin is forbidden when installation.typ=prod" -}}
{{- end -}}
{{- /* Feature: N13i (#350). Refuse non-boolean require_signed_authority_approvals and refuse
false when installation.typ=prod, covering both rendered values and --set-file input=... */ -}}
{{- if hasKey $in "require_signed_authority_approvals" -}}
{{- $inRsaa := index $in "require_signed_authority_approvals" -}}
{{- if not (kindIs "bool" $inRsaa) -}}
{{- fail "require_signed_authority_approvals of the input must be a boolean" -}}
{{- end -}}
{{- if and (not $inRsaa) (not (has $wantTyp (list "bau" "exp"))) -}}
{{- fail "require_signed_authority_approvals of the input: false is forbidden when installation.typ=prod" -}}
{{- end -}}
{{- end -}}
{{- /* Feature: N61 (SF1). Refuse `sim-clock` grants on any stream workload SPIFFE ID (any trust
domain, ASCII case-insensitive first path segment `stream`) on the final parsed input — covering
both rendered values and `--set-file input=...`. */ -}}
{{- range (dig "calls" list $in) -}}
{{- if eq (toString (dig "call" "" .)) "sim-clock" -}}
{{- $sub := toString (dig "subject" "" .) -}}
{{- if hasPrefix "spiffe://" (lower $sub) -}}
{{- $rest := trimPrefix "spiffe://" (lower $sub) -}}
{{- $parts := splitList "/" $rest -}}
{{- if and (gt (len $parts) 1) (eq (index $parts 1) "stream") -}}
{{- fail (printf "calls: %s is a stream workload and may not hold sim-clock" $sub) -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- /* Feature: N51d. Refuse a raw input that mixes `forge.token` and `forge.oidc`. */ -}}
{{- $forgeIn := dig "forge" dict $in -}}
{{- if and (hasKey $forgeIn "token") (hasKey $forgeIn "oidc") -}}
{{- fail "forge of the input: token and oidc are mutually exclusive" -}}
{{- end -}}
{{- $file -}}
{{- end -}}

{{- /* Feature: N60. Whether the node signs through the key management service itself, under the
pod's identity: `signer.region`, or `key_service.region` of the input the values give. */ -}}
{{- define "nexus-kernel.signs-with-service" -}}
{{- if .Values.input -}}
{{- if dig "key_service" "region" "" (fromJson .Values.input) -}}true{{- end -}}
{{- else if .Values.signer.region -}}true{{- end -}}
{{- end -}}

{{- /* Feature: N51d. Whether the node authenticates to the forge via projected ServiceAccount
JWT OIDC exchange (`forge.oidc` in values or in a raw `.Values.input` file). */ -}}
{{- define "nexus-kernel.forge-oidc" -}}
{{- if .Values.input -}}
{{- if hasKey (dig "forge" dict (fromJson .Values.input)) "oidc" -}}true{{- end -}}
{{- else -}}
{{- $oidc := .Values.forge.oidc | default dict -}}
{{- if or (ne (toString ($oidc.clientId | default "")) "") (ne (toString ($oidc.scope | default "")) "") (ne (toString ($oidc.tokenEndpoint | default "")) "") -}}true{{- end -}}
{{- end -}}
{{- end -}}

{{- /* Feature: N51d. Audience for the projected ServiceAccount token used by `forge.oidc`:
`edge.issuer` of `.Values.input`, or `installation.issuer`. */ -}}
{{- define "nexus-kernel.forge-oidc-audience" -}}
{{- if .Values.input -}}
{{- required "edge.issuer of input names the identity service for forge.oidc" (dig "edge" "issuer" "" (fromJson .Values.input)) -}}
{{- else -}}
{{- required "installation.issuer names the identity service for forge.oidc" .Values.installation.issuer -}}
{{- end -}}
{{- end -}}

{{- /* The pod takes keys of its identity: for the key service itself, or for the object store
without the Secret of its keys. */ -}}
{{- define "nexus-kernel.pod-identity" -}}
{{- if or (include "nexus-kernel.signs-with-service" .) (and .Values.objectStore.bucket (not .Values.secrets.objectStore)) -}}true{{- end -}}
{{- end -}}

{{- /* The flags of Pod Security `restricted` for each container (REPORT.md section 8.1). */ -}}
{{- define "nexus-kernel.restricted" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
runAsNonRoot: true
runAsUser: 65532
runAsGroup: 65532
capabilities:
  drop: [ALL]
seccompProfile:
  type: RuntimeDefault
{{- end -}}

{{- /* The database of a container: its URL from the Secret `secret`, and the CA of TLS to it. */ -}}
{{- define "nexus-kernel.database" -}}
- name: NEXUS_NODE_DATABASE
  valueFrom:
    secretKeyRef:
      name: {{ .secret | quote }}
      key: url
{{- if .root.Values.secrets.databaseCa }}
- name: NEXUS_NODE_DATABASE_CA
  value: /etc/nexus/database/ca.pem
{{- end }}
{{- if .root.Values.objectStore.bucket }}
- name: NEXUS_NODE_BLOBS_S3_BUCKET
  value: {{ .root.Values.objectStore.bucket | quote }}
{{- end }}
{{- end -}}

{{- /* Found in review: the key set comes from the origin of the issuer, `https://host[:port]`,
unless `edgeKeys.otherOrigin` says it may come from another; the issuer is the input's where the
values give the input. */ -}}
{{- define "nexus-kernel.edge-origin" -}}
{{- $issuer := .Values.installation.issuer -}}
{{- if .Values.input -}}
{{- $issuer = dig "edge" "issuer" "" (fromJson .Values.input) -}}
{{- end -}}
{{- $origin := regexFind "^https://[^/]+" $issuer -}}
{{- if and (not .Values.edgeKeys.otherOrigin) (ne (regexFind "^https://[^/]+" .Values.edgeKeys.url) $origin) -}}
{{- fail (printf "edgeKeys.url is not on the origin %q of the issuer: edgeKeys.otherOrigin allows another" $origin) -}}
{{- end -}}
{{- end -}}

{{- /* Found in review: the egress rules of `egress` for the members `names`, in their order, and
then the rules `more` of the chart's own. */ -}}
{{- define "nexus-kernel.egress" -}}
{{- $rules := list -}}
{{- range $name := .names -}}
{{- $rules = concat $rules (index $.root.Values.egress $name | default list) -}}
{{- end -}}
{{- $rules = concat $rules (.more | default list) -}}
{{- if $rules -}}
egress:
  {{- toYaml $rules | nindent 2 }}
{{- else -}}
egress: []
{{- end -}}
{{- end -}}
