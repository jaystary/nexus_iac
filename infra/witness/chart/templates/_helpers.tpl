{{- define "witness.validate" -}}
{{- if eq .Values.witnessName .Values.witnessedInstallation -}}
  {{- fail (printf "D17: witnessName (%s) must differ from witnessedInstallation (%s)" .Values.witnessName .Values.witnessedInstallation) -}}
{{- end -}}
{{- if eq .Values.witnessClusterName .Values.witnessedInstallation -}}
  {{- fail (printf "D17: witnessClusterName (%s) must never equal witnessedInstallation (%s); witness must run off-host" .Values.witnessClusterName .Values.witnessedInstallation) -}}
{{- end -}}
{{- if and (eq .Values.typ "prod") .Values.allowSameAccountNonProd -}}
  {{- fail "D17: allowSameAccountNonProd is forbidden when typ is prod" -}}
{{- end -}}
{{- if and (eq .Values.witnessAccountId .Values.witnessedAccountId) (not (and (ne .Values.typ "prod") .Values.allowSameAccountNonProd)) -}}
  {{- fail (printf "D17: witnessAccountId (%s) must be disjoint from witnessedAccountId (%s)" .Values.witnessAccountId .Values.witnessedAccountId) -}}
{{- end -}}
{{- if ne .Values.checkpointFormat "c2sp-3line-no-extensions" -}}
  {{- fail (printf "OD-NS-05: checkpointFormat must be c2sp-3line-no-extensions (got %q)" .Values.checkpointFormat) -}}
{{- end -}}
{{- $cadence := int .Values.cadenceMinutes -}}
{{- if or (lt $cadence 1) (gt $cadence 5) -}}
  {{- fail (printf "OD-NS-05: cadenceMinutes must be in 1..=5 (got %d)" $cadence) -}}
{{- end -}}
{{- $algo := .Values.keyAlgorithm -}}
{{- if and (or (eq $algo "dual") (eq $algo "ml-dsa-44")) (empty .Values.kms.mlDsa44KeyArn) -}}
  {{- fail (printf "OD-NS-05: keyAlgorithm=%s requires kms.mlDsa44KeyArn" $algo) -}}
{{- end -}}
{{- if and (or (eq $algo "dual") (eq $algo "ed25519")) (empty .Values.kms.ed25519KeyArn) -}}
  {{- fail (printf "OD-NS-05: keyAlgorithm=%s requires kms.ed25519KeyArn" $algo) -}}
{{- end -}}
{{- if and (not (empty .Values.kms.mlDsa44KeyArn)) (not (contains (printf ":%s:key/" .Values.witnessAccountId) .Values.kms.mlDsa44KeyArn)) -}}
  {{- fail "D17: kms.mlDsa44KeyArn must belong to witnessAccountId" -}}
{{- end -}}
{{- if and (not (empty .Values.kms.ed25519KeyArn)) (not (contains (printf ":%s:key/" .Values.witnessAccountId) .Values.kms.ed25519KeyArn)) -}}
  {{- fail "D17: kms.ed25519KeyArn must belong to witnessAccountId" -}}
{{- end -}}
{{- end -}}

{{- define "witness.imageRef" -}}
{{- printf "%s:%s@%s" .Values.image.repository .Values.image.tag .Values.image.digest -}}
{{- end -}}

{{- define "witness.labels" -}}
app.kubernetes.io/name: witness-replay-verifier
app.kubernetes.io/instance: {{ .Values.witnessName | quote }}
app.kubernetes.io/part-of: nexus-evidence-core
app.kubernetes.io/managed-by: {{ .Release.Service | quote }}
{{- end -}}

{{- define "witness.env" -}}
- name: WITNESS_ORIGIN
  value: {{ .Values.origin | quote }}
- name: WITNESS_CHECKPOINT_FORMAT
  value: {{ .Values.checkpointFormat | quote }}
- name: WITNESS_NO_CHECKPOINT_EXTENSIONS
  value: "true"
- name: WITNESS_KEY_ALGORITHM
  value: {{ .Values.keyAlgorithm | quote }}
- name: WITNESSED_INSTALLATION
  value: {{ .Values.witnessedInstallation | quote }}
- name: WITNESSED_BLOBS_BUCKET_ARN
  value: {{ .Values.witnessed.blobsBucketArn | quote }}
- name: WITNESSED_BLOBS_REGION
  value: {{ .Values.witnessed.blobsRegion | quote }}
- name: WITNESSED_SIGNER_PUBLIC_KEYS_HEX
  value: {{ join "," .Values.witnessed.signerPublicKeysHex | quote }}
- name: WITNESS_ARCHIVE_BUCKET
  value: {{ .Values.archive.bucket | quote }}
- name: WITNESS_ARCHIVE_REGION
  value: {{ .Values.archive.region | quote }}
{{- if .Values.kms.mlDsa44KeyArn }}
- name: WITNESS_KMS_MLDSA44_KEY_ARN
  value: {{ .Values.kms.mlDsa44KeyArn | quote }}
{{- end }}
{{- if .Values.kms.ed25519KeyArn }}
- name: WITNESS_KMS_ED25519_KEY_ARN
  value: {{ .Values.kms.ed25519KeyArn | quote }}
{{- end }}
{{- if .Values.dailyAnchorTargetUrl }}
- name: WITNESS_DAILY_ANCHOR_URL
  value: {{ .Values.dailyAnchorTargetUrl | quote }}
{{- end }}
{{- end -}}
