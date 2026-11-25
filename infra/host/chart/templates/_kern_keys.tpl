{{- /* Single canonical Cell key-list JSON builder shared by vorlagen/core/application.yaml (declarations.keys)
     and vorlagen/workspaces/kernel-key-list.yaml (ConfigMap/nexus-cell-key-list for workspace-controller).
     In KMS mode (spec.core.signer.kms: true), builds the active Ed25519 key entry directly from
     rueck.kernSignerPublicKey (decoded by infra/datenbank from data.aws_kms_public_key.kern_signer) and
     optionally appends static verification keys from spec.core.keyList.list.keys (refusing duplicate IDs and
     >64 total keys). Returns a <<rueck:kernSignerPublicKey>> wait marker until the KMS public key is available.
     In endpoint mode (spec.core.signer.endpoint), uses spec.core.keyList.list and verifies its canonical digest
     and active signer key kinds (gate, checkpoint, report). */ -}}
{{- define "kern.keyListJson" -}}
{{- $core := .Values.spec.core -}}
{{- $signer := $core.signer | default dict -}}
{{- $isKms := $signer.kms | default false -}}
{{- if $isKms -}}
  {{- $pub := .Values.rueck.kernSignerPublicKey | default "<<rueck:kernSignerPublicKey>>" -}}
  {{- if contains "<<rueck:" $pub -}}
    {{- $pub -}}
  {{- else -}}
    {{- if or (not (regexMatch "^[0-9a-f]{64}$" $pub)) (eq $pub "0000000000000000000000000000000000000000000000000000000000000000") -}}
      {{- fail (printf "rueck.kernSignerPublicKey must be a non-zero 64-char lowercase hex Ed25519 key, got %q" $pub) -}}
    {{- end -}}
    {{- $keyId := required "spec.core.signer.key is required for KMS signing" $signer.key -}}
    {{- if hasPrefix "example-" $keyId -}}
      {{- fail (printf "spec.core.signer.key %q must not start with example-" $keyId) -}}
    {{- end -}}
    {{- $kinds := $signer.kinds | default (list "gate" "checkpoint" "report") -}}
    {{- if or (not (has "gate" $kinds)) (not (has "checkpoint" $kinds)) (not (has "report" $kinds)) -}}
      {{- fail (printf "spec.core.signer.kinds for KMS key %q must include gate, checkpoint, and report" $keyId) -}}
    {{- end -}}
    {{- $from := $signer.from | default "1970-01-01T00:00:00Z" -}}
    {{- $kmsEntry := dict "id" $keyId "scheme" "ed25519" "public" $pub "kinds" $kinds "from" $from -}}
    {{- if $signer.until -}}
      {{- $_ := set $kmsEntry "until" $signer.until -}}
    {{- end -}}
    {{- $keys := list $kmsEntry -}}
    {{- $seen := dict $keyId true -}}
    {{- if $core.keyList -}}
      {{- $extraJson := $core.keyList.list | toJson -}}
      {{- $extraGot := printf "sha256:%s" ($extraJson | sha256sum) -}}
      {{- if ne $extraGot $core.keyList.digest -}}
        {{- fail (printf "spec.core.keyList.digest (%s) does not match canonical JSON sha256 (%s)" $core.keyList.digest $extraGot) -}}
      {{- end -}}
      {{- range $extra := $core.keyList.list.keys -}}
        {{- if hasKey $seen $extra.id -}}
          {{- fail (printf "spec.core.keyList.list.keys duplicates key id %q" $extra.id) -}}
        {{- end -}}
        {{- $_ := set $seen $extra.id true -}}
        {{- $keys = append $keys $extra -}}
      {{- end -}}
    {{- end -}}
    {{- if gt (len $keys) 64 -}}
      {{- fail (printf "merged kernel key list has %d keys (max 64)" (len $keys)) -}}
    {{- end -}}
    {{- dict "keys" $keys | toJson -}}
  {{- end -}}
{{- else if $core.keyList -}}
  {{- if gt (len $core.keyList.list.keys) 64 -}}
    {{- fail (printf "spec.core.keyList.list.keys has %d keys (max 64)" (len $core.keyList.list.keys)) -}}
  {{- end -}}
  {{- $json := $core.keyList.list | toJson -}}
  {{- $got := printf "sha256:%s" ($json | sha256sum) -}}
  {{- if ne $got $core.keyList.digest -}}
    {{- fail (printf "spec.core.keyList.digest (%s) does not match canonical JSON sha256 (%s)" $core.keyList.digest $got) -}}
  {{- end -}}
  {{- $seen := dict -}}
  {{- $byId := dict -}}
  {{- range $k := $core.keyList.list.keys -}}
    {{- if hasKey $seen $k.id -}}
      {{- fail (printf "spec.core.keyList.list.keys duplicates key id %q" $k.id) -}}
    {{- end -}}
    {{- $_ := set $seen $k.id true -}}
    {{- $_ := set $byId $k.id $k -}}
  {{- end -}}
  {{- if $signer.endpoint -}}
    {{- $sEntry := index $byId $signer.key -}}
    {{- if not $sEntry -}}
      {{- fail (printf "spec.core.signer.key %q is not present in spec.core.keyList.list.keys" $signer.key) -}}
    {{- end -}}
    {{- if or (not (has "gate" $sEntry.kinds)) (not (has "checkpoint" $sEntry.kinds)) (not (has "report" $sEntry.kinds)) -}}
      {{- fail (printf "spec.core.signer.key %q must include gate, checkpoint, and report kinds in spec.core.keyList.list.keys" $signer.key) -}}
    {{- end -}}
  {{- end -}}
  {{- $json -}}
{{- else if $signer.endpoint -}}
  {{- fail "spec.core.keyList is required when spec.core.signer.endpoint is set" -}}
{{- else -}}
  {{- "<<rueck:kernSignerPublicKey>>" -}}
{{- end -}}
{{- end -}}
