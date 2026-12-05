{{- /* Shared validation helpers for spec.eintritt.mcp and Part B normen-intake (Gateway/entry listener budget and SPIFFE identity). */ -}}
{{- define "eintritt.normenIntakeStream" -}}
{{- $normen := dig "components" "normen" dict .Values.spec -}}
{{- if and (eq (dig "ready" false $normen) true) (eq (dig "intake" "enabled" false $normen) true) -}}
{{- toString (default "" $normen.stream) -}}
{{- end -}}
{{- end -}}

{{- define "eintritt.normenIntakeUploadPort" -}}
{{- $normen := dig "components" "normen" dict .Values.spec -}}
{{- $p := int (dig "intake" "uploadPort" 8445 $normen) -}}
{{- $cp := int (dig "intake" "controlPort" 8444 $normen) -}}
{{- if or (lt $p 1024) (gt $p 65535) (eq $p $cp) (eq $p 8081) -}}
{{- fail (printf "spec.components.normen.intake.uploadPort %d must be in 1024..=65535 and distinct from controlPort (%d) and probePort 8081" $p $cp) -}}
{{- end -}}
{{- $p -}}
{{- end -}}

{{- define "eintritt.normenIntakeMaxBytes" -}}
{{- $normen := dig "components" "normen" dict .Values.spec -}}
{{- $m := int (dig "intake" "maxRequestBytes" 52428800 $normen) -}}
{{- if or (lt $m 1) (gt $m 52428800) -}}
{{- fail (printf "spec.components.normen.intake.maxRequestBytes %d must be in 1..=52428800 (<= 50 MiB)" $m) -}}
{{- end -}}
{{- $m -}}
{{- end -}}

{{- define "eintritt.normenIntakeSpiffeId" -}}
{{- $stream := include "eintritt.normenIntakeStream" . -}}
{{- if $stream -}}
{{- $td := required "installation.trustDomain is required with spec.components.normen.intake.enabled: true" .Values.installation.trustDomain -}}
{{- printf "spiffe://%s/ns/rule-store/sa/normen-intake" $td -}}
{{- end -}}
{{- end -}}

{{- define "eintritt.werkbankStreams" -}}
{{- $wb := (.Values.spec.eintritt | default dict).werkbank | default dict -}}
{{- $names := list -}}
{{- range $s := ($wb.streams | default list) -}}
  {{- if $s.name -}}{{- $names = append $names $s.name -}}{{- end -}}
{{- end -}}
{{- join "," $names -}}
{{- end -}}

{{- define "eintritt.werkbankKernelDirectEnabled" -}}
{{- $wb := (.Values.spec.eintritt | default dict).werkbank | default dict -}}
{{- if eq (dig "kernelDirect" "enabled" false $wb) true -}}
true
{{- end -}}
{{- end -}}

{{- define "eintritt.werkbankNeedsSpiffe" -}}
{{- $wb := (.Values.spec.eintritt | default dict).werkbank | default dict -}}
{{- $needs := eq (dig "kernelDirect" "enabled" false $wb) true -}}
{{- range $s := ($wb.streams | default list) -}}
  {{- if not (empty (dig "staticBundle" "spiffePath" "" $s)) -}}
    {{- $needs = true -}}
  {{- end -}}
{{- end -}}
{{- if $needs -}}
true
{{- end -}}
{{- end -}}

{{- /* Authoritative listener-level Override CEL clause for /kernel-direct on apps-<stream> (H1).
       Because entry-apps-<stream>-fail-closed uses strategy.inheritance: Override on traffic.authorization,
       all /kernel-direct CSRF and case-variant checks MUST live inside the listener Override policy itself
       across werkbank.yaml, mcp.yaml, and normen-uploads.yaml so route-level policies can never be shadowed.
       Unallowlisted lowercase /kernel-direct/* paths (e.g. /kernel-direct/v1/webauthn-revoke) pass through
       strictly to HTTPRoute rule kernel-direct-deny (zero backendRefs) which returns HTTP 404. */ -}}
{{- define "eintritt.werkbankAppsAuthClause" -}}
{{- $root := .ctx -}}
{{- $sName := .stream -}}
{{- $eintritt := $root.Values.spec.eintritt | default dict -}}
{{- $wb := $eintritt.werkbank | default dict -}}
{{- if eq (dig "kernelDirect" "enabled" false $wb) true -}}
  {{- $matched := false -}}
  {{- range $ws := ($wb.streams | default list) -}}
    {{- if eq $ws.name $sName -}}{{- $matched = true -}}{{- end -}}
  {{- end -}}
  {{- if $matched -}}
    {{- $appDomain := $eintritt.appDomain | default "" -}}
    {{- $connect := ($root.Values.spec.workspaces | default dict).connect | default dict -}}
    {{- $entryPort := int ($wb.entryPort | default ($connect.entryPort | default 443)) -}}
    {{- $appsHost := printf "%s.%s" $sName $appDomain -}}
    {{- $origin := ternary (printf "https://%s" $appsHost) (printf "https://%s:%d" $appsHost $entryPort) (eq $entryPort 443) -}}
    {{- printf " && (!request.path.matches('(?i)^/kernel-direct(/|$)') || (request.path.startsWith('/kernel-direct') && (!(request.path == '/kernel-direct/v1/hold-v3-inspect' || request.path == '/kernel-direct/v1/hold-v3-challenge' || request.path == '/kernel-direct/v1/webauthn-list') || (request.method == 'POST' && !('upgrade' in request.headers) && ('content-type' in request.headers) && request.headers['content-type'].matches('(?i)^application/json(\\\\s*;\\\\s*charset=utf-8)?$') && ('sec-fetch-site' in request.headers) && request.headers['sec-fetch-site'] == 'same-origin' && ('origin' in request.headers) && request.headers['origin'] == '%s'))))" $origin -}}
  {{- end -}}
{{- end -}}
{{- end -}}

{{- define "eintritt.werkbankStreamHasKernelDirect" -}}
{{- $root := .ctx -}}
{{- $sName := .stream -}}
{{- $wb := ($root.Values.spec.eintritt | default dict).werkbank | default dict -}}
{{- if eq (dig "kernelDirect" "enabled" false $wb) true -}}
  {{- range $ws := ($wb.streams | default list) -}}
    {{- if eq $ws.name $sName -}}true{{- end -}}
  {{- end -}}
{{- end -}}
{{- end -}}

{{- define "eintritt.checkListenerBudget" -}}
{{- $eintritt := .Values.spec.eintritt | default dict -}}
{{- $mcp := $eintritt.mcp -}}
{{- $normenStream := include "eintritt.normenIntakeStream" . -}}
{{- $wb := $eintritt.werkbank -}}
{{- if or $mcp $normenStream $wb -}}
{{- $streams := ($mcp | default dict).streams | default list -}}
{{- $hasConnect := not (empty ((.Values.spec.workspaces | default dict).connect)) -}}
{{- $hasAppDomain := not (empty $eintritt.appDomain) -}}
{{- $hasBroker := not (empty (($mcp | default dict).intakeBroker)) -}}
{{- $base := add 1 (ternary 1 0 $hasConnect) (ternary 1 0 $hasAppDomain) -}}
{{- $perStream := ternary 2 1 $hasBroker -}}
{{- $mcpNames := list -}}
{{- range $s := $streams -}}
  {{- if $s.name -}}{{- $mcpNames = append $mcpNames $s.name -}}{{- end -}}
{{- end -}}
{{- $appsEmitted := dict -}}
{{- if $hasBroker -}}
  {{- range $n := $mcpNames -}}
    {{- $_ := set $appsEmitted $n true -}}
  {{- end -}}
{{- end -}}
{{- $extraApps := 0 -}}
{{- if and $normenStream (not (hasKey $appsEmitted $normenStream)) -}}
  {{- $extraApps = add $extraApps 1 -}}
  {{- $_ := set $appsEmitted $normenStream true -}}
{{- end -}}
{{- range $ws := (($wb | default dict).streams | default list) -}}
  {{- if and $ws.name (not (hasKey $appsEmitted $ws.name)) -}}
    {{- $extraApps = add $extraApps 1 -}}
    {{- $_ := set $appsEmitted $ws.name true -}}
  {{- end -}}
{{- end -}}
{{- $total := add $base (mul $perStream (len $streams)) $extraApps -}}
{{- if gt $total 64 -}}
{{- $maxStreams := div (sub (sub 64 $base) $extraApps) $perStream -}}
{{- fail (printf "Gateway/entry would render %d listeners (exceeds Gateway API maxItems 64); spec.eintritt.{mcp,werkbank}.streams allows at most %d stream(s) with this configuration" $total $maxStreams) -}}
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
