{{- /* Shared validation helpers for spec.eintritt.mcp (Gateway/entry listener budget and C9 intakeBroker SPIFFE identity). */ -}}
{{- define "eintritt.checkListenerBudget" -}}
{{- $eintritt := .Values.spec.eintritt | default dict -}}
{{- $mcp := $eintritt.mcp -}}
{{- if $mcp -}}
{{- $streams := $mcp.streams | default list -}}
{{- $hasConnect := not (empty ((.Values.spec.workspaces | default dict).connect)) -}}
{{- $hasAppDomain := not (empty $eintritt.appDomain) -}}
{{- $hasBroker := not (empty $mcp.intakeBroker) -}}
{{- $base := add 1 (ternary 1 0 $hasConnect) (ternary 1 0 $hasAppDomain) -}}
{{- $perStream := ternary 2 1 $hasBroker -}}
{{- $total := add $base (mul $perStream (len $streams)) -}}
{{- if gt $total 64 -}}
{{- $maxStreams := div (sub 64 $base) $perStream -}}
{{- fail (printf "Gateway/entry would render %d listeners (exceeds Gateway API maxItems 64); spec.eintritt.mcp.streams allows at most %d stream(s) with this configuration" $total $maxStreams) -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{- define "eintritt.intakeBrokerSpiffeId" -}}
{{- $broker := ((.Values.spec.eintritt | default dict).mcp | default dict).intakeBroker -}}
{{- if and $broker (hasKey $broker "spiffePath") (not (empty $broker.spiffePath)) -}}
{{- $p := toString $broker.spiffePath -}}
{{- if or (gt (len $p) 200) (not (regexMatch "^[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*$" $p)) -}}
{{- fail (printf "spec.eintritt.mcp.intakeBroker.spiffePath %q must be a valid relative SPIFFE path (<= 200 chars)" $p) -}}
{{- end -}}
{{- $segs := splitList "/" $p -}}
{{- range $seg := $segs -}}
{{- if or (eq $seg "") (eq $seg ".") (eq $seg "..") -}}
{{- fail (printf "spec.eintritt.mcp.intakeBroker.spiffePath %q must not contain empty or dot segments" $p) -}}
{{- end -}}
{{- end -}}
{{- $first := lower (index $segs 0) -}}
{{- if has $first (list "stream" "adapter" "scheduler") -}}
{{- fail (printf "spec.eintritt.mcp.intakeBroker.spiffePath %q must not target reserved %s/ SPIFFE path (C9)" $p $first) -}}
{{- end -}}
{{- $core := .Values.spec.core | default dict -}}
{{- $kernelPath := lower ($core.kernelPath | default "core/kernel") -}}
{{- $ctrlPath := lower ($core.controllerPath | default "core/workspace-controller") -}}
{{- $reservedExact := list "entry/gateway" "core/gateway" "core/gateway-internal" $kernelPath $ctrlPath -}}
{{- if has (lower $p) $reservedExact -}}
{{- fail (printf "spec.eintritt.mcp.intakeBroker.spiffePath %q must not target reserved platform SPIFFE path %q" $p (lower $p)) -}}
{{- end -}}
{{- $td := required "installation.trustDomain is required with spec.eintritt.mcp.intakeBroker.spiffePath" .Values.installation.trustDomain -}}
{{- $uri := printf "spiffe://%s/%s" $td $p -}}
{{- if gt (len $uri) 256 -}}
{{- fail (printf "spec.eintritt.mcp.intakeBroker.spiffePath renders SPIFFE URI %q of length %d (exceeds AgentgatewayPolicy verifySubjectAltNames maxLength 256)" $uri (len $uri)) -}}
{{- end -}}
{{- $uri -}}
{{- end -}}
{{- end -}}
