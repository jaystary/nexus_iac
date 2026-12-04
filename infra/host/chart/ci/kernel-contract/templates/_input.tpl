{{- /*
Feature: N56c. The node input of an installation with the workspace layer (kernel/README.md,
"Installing the core"; crates/kernel-node/src/config.rs), as JSON text, from the names of the
values and the declarations of the Factory:

- the controller of the layer, one fixed SPIFFE id, holds exactly seven rights: `gate` for the
  kinds `code` and `authority` (N13i), `usage-append` for the standing Task `betrieb/{stream}` of
  each Stream, `stream-open`, `stream-quiesce` and `stream-resume`, each for the Factory, and
  `publish` for the Cell (N13i: the declarations after a change of kind `authority`), so the
  input needs `declarations.publish`;
- the rights of the calls are the controller's, then the pattern's reads below, then
  `declarations.calls` (the generated values file's), then `installationCalls` (the
  installation's own, N13i), in that order, so neither replaces the other; no right of either is the controller's, and none binds `{stream}` but by
  the pattern below;
- a workload of a Stream is `spiffe://<trust domain>/stream/<stream>` and reads the runs of the
  capabilities of `streams.reads` in its own Stream;
- the node's own SPIFFE id is `spiffe_id` (N55a), from `installation.kernel`; it and the
  controller's are paths of segments, neither under `stream/`, and not the same;
- every member it renders, and `forge`, `svid` and `views_key`, is the chart's: `declarations`
  brings none of them; `svid`, the directory of the SVID it mounts, where `declarations.adapters`
  names an adapter, which the node calls with it;
  it copies the members of `declarations` that `$declared` lists and no other, the list of
  `values.schema.json`, so a values file merged under the installation's own puts no other
  member into the input, also where the schema is skipped (#215);
- the chains are the layer's scheme, with `{factory}` and `{stream}`;
- the files it reads stand where the Deployment mounts them: the SVID of the node, the key set of
  the identity service that the key-set job writes, the roots of the forge;
- Feature: N60. the key service is the stand-in at `signer.endpoint`, or with `signer.region`
  the key management service of that region itself, the key as it names it `signer.serviceKey`,
  its certificate verified against the CA bundle of the image.
*/ -}}
{{- define "nexus-kernel.svid" -}}/var/run/nexus/svid{{- end -}}
{{- define "nexus-kernel.edge" -}}/var/run/nexus/edge{{- end -}}
{{- define "nexus-kernel.forge" -}}/etc/nexus/forge{{- end -}}

{{- /* The path `.path` of the value `installation.<.name>` under the trust domain: segments of
letters, digits, `.`, `-` and `_`, none empty, `.` or `..` (the SPIFFE ID specification, section
2), and not under `stream/`, where the workloads of the Streams are. */ -}}
{{- define "nexus-kernel.path" -}}
{{- $path := required (printf "installation.%s names a path under the trust domain" .name) .path -}}
{{- if hasPrefix "stream/" $path -}}
{{- fail (printf "installation.%s: %s is under stream/, the path of the workloads of the Streams" .name $path) -}}
{{- end -}}
{{- range $segment := splitList "/" $path -}}
{{- if or (has $segment (list "" "." "..")) (not (regexMatch "^[A-Za-z0-9._-]+$" $segment)) -}}
{{- fail (printf "installation.%s: %s has a segment that is empty, . or .. or of other characters" $.name $path) -}}
{{- end -}}
{{- end -}}
{{- $path -}}
{{- end -}}

{{- define "nexus-kernel.key-service" -}}
{{- $signer := dict "key" (required "signer.key" .Values.signer.key) -}}
{{- if .Values.signer.region -}}
{{- $_ := set $signer "region" .Values.signer.region -}}
{{- $_ := set $signer "service_key" .Values.signer.serviceKey -}}
{{- $_ := set $signer "roots" "/etc/ssl/certs/ca-certificates.crt" -}}
{{- else -}}
{{- if eq (dig "typ" "prod" .Values.installation) "prod" -}}
{{- fail "installation.typ=prod refuses the plain-HTTP stand-in signer (signer.endpoint / key_service): configure signer.region and signer.serviceKey, or set installation.typ to bau or exp" -}}
{{- end -}}
{{- $_ := set $signer "endpoint" (required "signer.endpoint names the key service" .Values.signer.endpoint) -}}
{{- end -}}
{{- toJson $signer -}}
{{- end -}}

{{- define "nexus-kernel.input" -}}
{{- $i := .Values.installation -}}
{{- $typ := "prod" -}}
{{- if hasKey $i "typ" -}}
{{- if not (kindIs "invalid" (index $i "typ")) -}}
{{- $typ = index $i "typ" -}}
{{- end -}}
{{- end -}}
{{- if or (not (kindIs "string" $typ)) (not (has $typ (list "prod" "bau" "exp"))) -}}
{{- fail (printf "installation.typ %v is invalid: expected one of prod, bau, exp" $typ) -}}
{{- end -}}
{{- /* Feature: N56c (nexus_iac#175). Optional monotonic non-production cell generation
appended to `origin` on `bau`/`exp` only; refused fail-closed on `prod` or omitted `typ`. */ -}}
{{- $generation := "" -}}
{{- if hasKey $i "generation" -}}
{{- $rawGen := index $i "generation" -}}
{{- if not (kindIs "invalid" $rawGen) -}}
{{- if not (kindIs "string" $rawGen) -}}
{{- fail (printf "installation.generation must be a string (got %T)" $rawGen) -}}
{{- end -}}
{{- $generation = $rawGen -}}
{{- end -}}
{{- end -}}
{{- if ne $generation "" -}}
{{- if or (not (regexMatch "^gen-[0-9]{4}$" $generation)) (eq $generation "gen-0000") -}}
{{- fail (printf "installation.generation %q must match ^gen-[0-9]{4}$ and must not be gen-0000" $generation) -}}
{{- end -}}
{{- if not (has $typ (list "bau" "exp")) -}}
{{- fail (printf "installation.generation %q is forbidden when installation.typ=%s (bau or exp only)" $generation $typ) -}}
{{- end -}}
{{- end -}}
{{- $td := required "installation.trustDomain names the trust domain" $i.trustDomain -}}
{{- $factory := required "installation.factory names the Factory" $i.factory -}}
{{- $origin := printf "%s/%s/journal" $td $factory -}}
{{- if ne $generation "" -}}
{{- $origin = printf "%s/%s/journal/%s" $td $factory $generation -}}
{{- end -}}
{{- $controller := printf "spiffe://%s/%s" $td (include "nexus-kernel.path" (dict "name" "controller" "path" $i.controller)) -}}
{{- $kernel := printf "spiffe://%s/%s" $td (include "nexus-kernel.path" (dict "name" "kernel" "path" $i.kernel)) -}}
{{- if eq $kernel $controller -}}
{{- fail "installation.kernel is the controller's path: the node and the controller are two" -}}
{{- end -}}
{{- $stream := printf "spiffe://%s/stream/{stream}" $td -}}
{{- range $kind := list "wasm-fuel" "wasm-pages" -}}
{{- if hasKey ($i.usageKinds | default dict) $kind -}}
{{- fail (printf "installation.usageKinds: %s is the worker's usage kind" $kind) -}}
{{- end -}}
{{- end -}}
{{- $calls := list (dict "subject" $controller "call" "gate" "capability" "" "object_type" "code") -}}
{{- $calls = append $calls (dict "subject" $controller "call" "gate" "capability" "" "object_type" "authority") -}}
{{- $calls = append $calls (dict "subject" $controller "call" "publish" "capability" "" "object_type" "") -}}
{{- $calls = append $calls (dict "subject" $controller "call" "usage-append" "capability" "" "object_type" $factory "tasks" (list "betrieb/{stream}")) -}}
{{- range $call := list "stream-open" "stream-quiesce" "stream-resume" -}}
{{- $calls = append $calls (dict "subject" $controller "call" $call "capability" "" "object_type" $factory) -}}
{{- end -}}
{{- range $capability := .Values.streams.reads -}}
{{- range $call := list "project" "fold" "records" -}}
{{- $calls = append $calls (dict "subject" $stream "call" $call "capability" $capability "object_type" "") -}}
{{- end -}}
{{- end -}}
{{- $svid := include "nexus-kernel.svid" . -}}
{{- $edge := include "nexus-kernel.edge" . -}}
{{- $input := dict
  "chains" (dict
    "budget" "budget/{task}"
    "evidence" "evidenz/{factory}"
    "hold" "hold/{factory}/{id}"
    "install" "installation"
    "lease" "lease/{factory}/{id}"
    "mode" "modus/{factory}"
    "pointer" "zeiger/{factory}/{stream}/{capability}/{major}"
    "reservation" "reservierung/{factory}/{task}"
    "run" "ausfuehrung/{factory}/{stream}/{capability}/{run}"
    "scope" "bereich/{factory}"
    "stream" "stream/{factory}/{stream}"
    "task" "c-{capability}"
    "usage" "verbrauch/{factory}/{task}")
  "usage_kinds" (merge (dict "wasm-fuel" "fuel" "wasm-pages" "page") ($i.usageKinds | default dict))
  "worker" (dict
    "program" "/usr/local/bin/kernel-worker"
    "restarts" (dict "max" 3 "window" 60000)
    "usage" (dict "fuel" "wasm-fuel" "memory_pages" "wasm-pages"))
  "edge" (dict
    "issuer" (required "installation.issuer names the identity service" $i.issuer)
    "audience" (required "installation.audience" $i.audience)
    "keys_file" (printf "%s/keys.json" $edge)
    "digest_file" (printf "%s/digest" $edge))
  "workloads" (dict
    "trust_domain" $td
    "bundle" (printf "%s/svid_bundle.pem" $svid)
    "certificate" (printf "%s/svid.pem" $svid)
    "key" (printf "%s/svid_key.pem" $svid))
  "key_service" (include "nexus-kernel.key-service" . | fromJson)
  "latch" (dict "failures" 3 "window" 90000)
  "watch" (dict "runs" 3 "baseline" 500)
  "reservation_deadline" 60000
  "origin" $origin
  "spiffe_id" $kernel
  "installation_typ" $typ
-}}
{{- /* Feature: N13i (#350). Optional toggle mirroring kernel-node `require_signed_authority_approvals`:
refuses `false` fail-closed on prod or omitted installation.typ; omitted when unset so rendered
inputs remain byte-identical. */ -}}
{{- if hasKey $i "requireSignedAuthorityApprovals" -}}
{{- $rsaa := index $i "requireSignedAuthorityApprovals" -}}
{{- if not (kindIs "invalid" $rsaa) -}}
{{- if not (kindIs "bool" $rsaa) -}}
{{- fail "installation.requireSignedAuthorityApprovals must be a boolean" -}}
{{- end -}}
{{- if and (not $rsaa) (not (has $typ (list "bau" "exp"))) -}}
{{- fail "installation.requireSignedAuthorityApprovals=false is forbidden when installation.typ is prod or omitted" -}}
{{- end -}}
{{- $_ := set $input "require_signed_authority_approvals" $rsaa -}}
{{- end -}}
{{- end -}}
{{- /* Feature: N51d. Optional OAuth 2.0 client_credentials with RFC 7523 §2.2 federated-jwt
assertion for the forge; mutually exclusive with `secrets.forgeToken`. */ -}}
{{- with .Values.forge -}}
{{- $oidc := .oidc | default dict -}}
{{- $oidcClient := toString ($oidc.clientId | default "") -}}
{{- $oidcScope := toString ($oidc.scope | default "") -}}
{{- $oidcEndpoint := toString ($oidc.tokenEndpoint | default "") -}}
{{- $oidcEnabled := or (ne $oidcClient "") (ne $oidcScope "") (ne $oidcEndpoint "") -}}
{{- $normalizedScope := "" -}}
{{- if $oidcEnabled -}}
{{- if not .endpoint -}}
{{- fail "forge.oidc requires forge.endpoint" -}}
{{- end -}}
{{- if or (eq $oidcClient "") (regexMatch "\\s" $oidcClient) -}}
{{- fail "forge.oidc.clientId is required and must not contain whitespace when forge.oidc is configured" -}}
{{- end -}}
{{- if $.Values.secrets.forgeToken -}}
{{- fail "forge.oidc and secrets.forgeToken are mutually exclusive" -}}
{{- end -}}
{{- if ne $oidcScope "" -}}
{{- $trimmedScope := trim $oidcScope -}}
{{- if eq $trimmedScope "" -}}
{{- fail "forge.oidc.scope must not be whitespace-only" -}}
{{- end -}}
{{- if not (regexMatch "^[\\x21\\x23-\\x5b\\x5d-\\x7e]+( +[\\x21\\x23-\\x5b\\x5d-\\x7e]+)*$" $trimmedScope) -}}
{{- fail (printf "forge.oidc.scope: invalid scope %q (space-separated RFC 6749 NQCHAR tokens only)" $oidcScope) -}}
{{- end -}}
{{- $scopeTokens := regexSplit " +" $trimmedScope -1 -}}
{{- range $tok := $scopeTokens -}}
{{- $tl := lower $tok -}}
{{- if or (hasPrefix "kc-admin-api" $tl) (hasPrefix "realm-management" $tl) -}}
{{- fail (printf "forge.oidc.scope: forbidden scope %s" $tok) -}}
{{- end -}}
{{- end -}}
{{- $normalizedScope = join " " $scopeTokens -}}
{{- end -}}
{{- end -}}
{{- if .endpoint -}}
{{- $forge := dict "endpoint" .endpoint "name" (required "forge.name" .name) "repositories" .repositories "bundle" (printf "%s/ca.pem" (include "nexus-kernel.forge" $)) -}}
{{- if $.Values.secrets.forgeToken -}}
{{- $_ := set $forge "token" "/var/run/nexus/forge-token/token" -}}
{{- end -}}
{{- if $oidcEnabled -}}
{{- $tokenEndpoint := $oidcEndpoint | default (printf "%s/protocol/openid-connect/token" (trimSuffix "/" (required "installation.issuer names the identity service" $i.issuer))) -}}
{{- if not (regexMatch "^https://[^\\s@?#/]+/[^\\s@?#]+$" $tokenEndpoint) -}}
{{- fail (printf "forge.oidc.tokenEndpoint: %s must be an https URL with a path and without userinfo, query or fragment" $tokenEndpoint) -}}
{{- end -}}
{{- $oidcCfg := dict "token_endpoint" $tokenEndpoint "client_id" $oidcClient "assertion_file" "/var/run/nexus/forge-oidc/token" "bundle" "/etc/nexus/edge-roots/ca.pem" -}}
{{- if ne $normalizedScope "" -}}
{{- $_ := set $oidcCfg "scope" $normalizedScope -}}
{{- end -}}
{{- $_ := set $forge "oidc" $oidcCfg -}}
{{- end -}}
{{- $_ := set $input "forge" $forge -}}
{{- end -}}
{{- /* Feature: N13i. The one repository a change of kind `authority` names: rendered always, so
the declarations never bring it, and empty none, so every such change closes. */ -}}
{{- if and .declarations (not (has .declarations (.repositories | default list))) -}}
{{- fail (printf "forge.declarations: %s is no repository of forge.repositories" .declarations) -}}
{{- end -}}
{{- $_ := set $input "authority_repository" (.declarations | default "") -}}
{{- end -}}
{{- /* Feature: N21a. The cursor key of the views from its Secret, which the views need. */ -}}
{{- if .Values.secrets.viewsKey -}}
{{- $_ := set $input "views_key" "/var/run/nexus/views-key/key" -}}
{{- else if hasKey .Values.declarations "views" -}}
{{- fail "declarations.views needs secrets.viewsKey, the Secret of the cursor key" -}}
{{- end -}}
{{- /* Feature: N11c (#319). Versioned subject HMAC keyring from its Secret; required when
installation.typ is prod (default). */ -}}
{{- if .Values.secrets.subjectHmacKeys -}}
{{- $_ := set $input "subject_hmac_keys" "/var/run/nexus/subject-hmac/keys.json" -}}
{{- else if eq $typ "prod" -}}
{{- fail "installation.typ=prod requires secrets.subjectHmacKeys (subject_hmac_keys)" -}}
{{- end -}}
{{- /* Feature: N21b (C4). Optional adapter request-assertion HMAC keyring from its Secret;
required whenever `declarations.views` declares an `over: "object"` view. */ -}}
{{- if .Values.secrets.adapterAssertionKeys -}}
{{- $_ := set $input "adapter_assertion_keys" "/var/run/nexus/adapter-assertion/keys.json" -}}
{{- else if kindIs "slice" .Values.declarations.views -}}
{{- range $v := .Values.declarations.views -}}
{{- if and (kindIs "map" $v) (eq (toString $v.over) "object") -}}
{{- fail "declarations.views with over: \"object\" needs secrets.adapterAssertionKeys" -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- /* Feature: N21b (#298). Fail closed when `stockOnly` is non-boolean or placed on non-object views. */ -}}
{{- if kindIs "slice" .Values.declarations.views -}}
{{- range $v := .Values.declarations.views -}}
{{- if and (kindIs "map" $v) (hasKey $v "stockOnly") -}}
{{- if not (kindIs "bool" $v.stockOnly) -}}
{{- fail "declarations.views: stockOnly must be a boolean" -}}
{{- end -}}
{{- if ne (toString $v.over) "object" -}}
{{- fail "declarations.views: stockOnly requires over: \"object\"" -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- /* Feature: N21b. Optional Layer-2 installation start and stock-view rows merged beside declarations.authority. */ -}}
{{- with .Values.installationAuthority -}}
{{- $starts := .start | default list -}}
{{- $stockViews := .stockView | default list -}}
{{- if or (gt (len $starts) 0) (gt (len $stockViews) 0) -}}
{{- $tdPrefix := printf "spiffe://%s/" $td -}}
{{- $streamPrefix := printf "spiffe://%s/stream/" $td -}}
{{- range $entry := $starts -}}
{{- $subject := toString $entry.subject -}}
{{- if eq $subject $controller -}}
{{- fail (printf "installationAuthority.start: %s is the controller, which holds its seven rights only" $controller) -}}
{{- end -}}
{{- if eq $subject $kernel -}}
{{- fail (printf "installationAuthority.start: %s is the kernel's own SPIFFE id" $kernel) -}}
{{- end -}}
{{- if or (not (hasPrefix $tdPrefix $subject)) (eq $subject $tdPrefix) -}}
{{- fail (printf "installationAuthority.start: %s must be a SPIFFE id under trust domain %s" $subject $td) -}}
{{- end -}}
{{- $pathRest := trimPrefix $tdPrefix $subject -}}
{{- range $seg := splitList "/" $pathRest -}}
{{- if or (eq $seg "") (eq $seg ".") (eq $seg "..") -}}
{{- fail (printf "installationAuthority.start: %s contains an invalid SPIFFE path segment" $subject) -}}
{{- end -}}
{{- end -}}
{{- if or (contains "{stream}" $subject) (contains "*" $subject) (hasPrefix $streamPrefix (lower $subject)) -}}
{{- fail (printf "installationAuthority.start: %s must be a fixed non-stream subject" $subject) -}}
{{- end -}}
{{- end -}}
{{- $renderedStock := list -}}
{{- range $entry := $stockViews -}}
{{- $subject := toString $entry.subject -}}
{{- if eq $subject $controller -}}
{{- fail (printf "installationAuthority.stockView: %s is the controller, which holds its seven rights only" $controller) -}}
{{- end -}}
{{- if eq $subject $kernel -}}
{{- fail (printf "installationAuthority.stockView: %s is the kernel's own SPIFFE id" $kernel) -}}
{{- end -}}
{{- if or (not (hasPrefix $tdPrefix $subject)) (eq $subject $tdPrefix) -}}
{{- fail (printf "installationAuthority.stockView: %s must be a SPIFFE id under trust domain %s" $subject $td) -}}
{{- end -}}
{{- $pathRest := trimPrefix $tdPrefix $subject -}}
{{- range $seg := splitList "/" $pathRest -}}
{{- if or (eq $seg "") (eq $seg ".") (eq $seg "..") -}}
{{- fail (printf "installationAuthority.stockView: %s contains an invalid SPIFFE path segment" $subject) -}}
{{- end -}}
{{- end -}}
{{- if or (contains "{stream}" $subject) (contains "*" $subject) (hasPrefix $streamPrefix (lower $subject)) -}}
{{- fail (printf "installationAuthority.stockView: %s must be a fixed non-stream subject" $subject) -}}
{{- end -}}
{{- $cap := toString $entry.capability -}}
{{- $hasStart := false -}}
{{- range $s := $starts -}}
{{- if and (eq (toString $s.subject) $subject) (eq (toString $s.capability) $cap) -}}
{{- $hasStart = true -}}
{{- end -}}
{{- end -}}
{{- if not $hasStart -}}
{{- fail (printf "installationAuthority.stockView: (%s, %s) requires a matching installationAuthority.start entry" $subject $cap) -}}
{{- end -}}
{{- $renderedStock = append $renderedStock (dict "subject" $subject "object_type" (toString $entry.objectType) "capability" $cap) -}}
{{- end -}}
{{- $ia := dict "start" $starts -}}
{{- if gt (len $renderedStock) 0 -}}
{{- $_ := set $ia "stock_view" $renderedStock -}}
{{- end -}}
{{- $_ := set $input "installation_authority" $ia -}}
{{- end -}}
{{- end -}}
{{- if or .Values.declarations.adapters .Values.declarations.advisor -}}
{{- $_ := set $input "svid" $svid -}}
{{- end -}}
{{- $tk := .Values.trustKeys | default dict -}}
{{- $tkCm := $tk.configMap | default "" -}}
{{- $tkDigest := $tk.digest | default "" -}}
{{- if and $tkDigest (not $tkCm) -}}
{{- fail "trustKeys.digest requires trustKeys.configMap" -}}
{{- end -}}
{{- if $tkCm -}}
{{- if hasKey .Values.declarations "keys" -}}
{{- fail "trustKeys.configMap and declarations.keys are mutually exclusive: unset declarations.keys when using trustKeys.configMap" -}}
{{- end -}}
{{- if $tkDigest -}}
{{- if not (regexMatch "^sha256:[0-9a-f]{64}$" $tkDigest) -}}
{{- fail "trustKeys.digest must be sha256:<64 lowercase hex>" -}}
{{- end -}}
{{- $_ := set $input "keys" (dict "list_file" "/var/run/nexus/trust-keys/key-list.json" "digest" $tkDigest) -}}
{{- else -}}
{{- $_ := set $input "keys" (dict "list_file" "/var/run/nexus/trust-keys/key-list.json" "digest_file" "/var/run/nexus/trust-keys/digest") -}}
{{- end -}}
{{- else -}}
{{- $declKeys := required "declarations.keys is the key list of the Cell" .Values.declarations.keys -}}
{{- if or (not (kindIs "map" $declKeys)) (hasKey $declKeys "list_file") (hasKey $declKeys "digest_file") (not (hasKey $declKeys "list")) (not (hasKey $declKeys "digest")) -}}
{{- fail "declarations.keys must specify inline list and digest only (use trustKeys.configMap for file-backed keys)" -}}
{{- end -}}
{{- end -}}
{{- $declared := list "adapters" "advisor" "agent_templates" "authority" "bindings" "capabilities" "duties" "flow" "four_eyes" "gate" "heal" "inbound" "keys" "new_runs" "obligations" "org_policy" "principles" "publish" "questions" "rule_admissions" "rule_sets" "rule_signatures" "tables" "views" "windows" -}}
{{- range $member, $value := omit .Values.declarations "calls" -}}
{{- if or (hasKey $input $member) (has $member (list "forge" "svid" "views_key" "subject_hmac_keys" "adapter_assertion_keys" "installation_authority")) -}}
{{- fail (printf "declarations.%s is the chart's: it comes from the values of the installation" $member) -}}
{{- end -}}
{{- if not (has $member $declared) -}}
{{- fail (printf "declarations.%s is no member of the node input an installation brings" $member) -}}
{{- end -}}
{{- $_ := set $input $member $value -}}
{{- end -}}
{{- /* Feature: N58a. The node loads a right of `publish` only with the member `publish`; N13i:
the controller holds one, so `values.schema.json` requires it. */ -}}
{{- $given := list (list "declarations.calls" (.Values.declarations.calls | default list)) (list "installationCalls" (.Values.installationCalls | default list)) -}}
{{- range $source := $given -}}
{{- $name := index $source 0 -}}
{{- range $call := index $source 1 -}}
{{- $subject := toString $call.subject -}}
{{- if eq $subject $controller -}}
{{- fail (printf "%s: a right of the controller %s, which holds its seven rights only" $name $controller) -}}
{{- end -}}
{{- if and (contains "{stream}" $subject) (ne $subject $stream) -}}
{{- fail (printf "%s: %s binds {stream} outside %s" $name $subject $stream) -}}
{{- end -}}
{{- $subLower := lower $subject -}}
{{- $streamPrefix := lower (printf "spiffe://%s/stream" $td) -}}
{{- if and (eq $name "declarations.calls") (eq (toString $call.call) "sim-clock") -}}
{{- fail (printf "%s: sim-clock may only be granted via installationCalls, never declarations.calls" $name) -}}
{{- end -}}
{{- if and (eq (toString $call.call) "sim-clock") (or (eq $subLower $streamPrefix) (hasPrefix (printf "%s/" $streamPrefix) $subLower)) -}}
{{- fail (printf "%s: %s is a stream workload and may not hold sim-clock" $name $subject) -}}
{{- end -}}
{{- end -}}
{{- $calls = concat $calls (index $source 1) -}}
{{- end -}}
{{- $_ := set $input "calls" $calls -}}
{{- toJson $input -}}
{{- end -}}
