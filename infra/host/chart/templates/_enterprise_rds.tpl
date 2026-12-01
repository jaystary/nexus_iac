{{- /* Shared validation and migration-revision hashing for kind: schema-pg-rds
     (SPEC 4.11, 6.7, Issues #119, #174). Keeps enterprise-rds-eso.yaml and enterprise-rds-db.yaml strictly in lockstep
     on catalogConfigMap/catalogFile validation and fabrik.example.org/migration-revision even under
     --skip-schema-validation (SF1).
     Directory sync-bundles mode (catalogConfigMap set without catalogFile) is gated fail-closed on
     derived.adapterSupportsSyncBundles (set by infra/cell-addons/host.tf once kernel-contract/PIN.json pins a
     sync-bundles-capable schema-pg-adapter image), preventing standing manifests from silently invoking a CLI
     subcommand absent from the currently pinned image. */ -}}

{{- define "enterpriseRds.catalogFile" -}}
{{- $adapterName := .adapterName -}}
{{- $rds := .rds -}}
{{- $schemaCm := $rds.schemaConfigMap | default "" -}}
{{- $catalogCm := $rds.catalogConfigMap | default "" -}}
{{- if hasKey $rds "catalogFile" -}}
{{- if or (not (kindIs "string" $rds.catalogFile)) (not (regexMatch "^[A-Za-z0-9._-]{1,128}$" $rds.catalogFile)) (eq $rds.catalogFile ".") (hasPrefix ".." $rds.catalogFile) -}}
{{- fail (printf "spec.core.adapters[%s].rds.catalogFile %v must match ^[A-Za-z0-9._-]{1,128}$ and must not be '.' or start with '..'" $adapterName $rds.catalogFile) -}}
{{- end -}}
{{- $rds.catalogFile -}}
{{- else if not (empty $catalogCm) -}}
{{- if eq $catalogCm $schemaCm -}}
{{- fail (printf "spec.core.adapters[%s].rds.catalogConfigMap (%q) must differ from rds.schemaConfigMap in directory sync-bundles mode" $adapterName $catalogCm) -}}
{{- end -}}
{{- $syncBundlesSupported := eq (dig "adapterSupportsSyncBundles" false .derived) true -}}
{{- if not $syncBundlesSupported -}}
{{- fail (printf "spec.core.adapters[%s].rds directory sync-bundles mode (catalogConfigMap without catalogFile) is refused until kernel-contract/PIN.json pins a sync-bundles-capable schema-pg-adapter image (set rds.catalogFile explicitly for legacy single-file catalog-sync, or advance kernel-contract/PIN.json; Issue #174)" $adapterName) -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{- define "enterpriseRds.migrationRevision" -}}
{{- $bundleDigest := .bundleDigest | default "" -}}
{{- $generation := .generation | default "" -}}
{{- if and (not (empty $generation)) (or (not (kindIs "string" $generation)) (not (regexMatch "^gen-[0-9]{4}$" $generation)) (eq $generation "gen-0000")) -}}
{{- fail (printf "spec.core.generation %v must match ^gen-[0-9]{4}$ and must not be 'gen-0000'" $generation) -}}
{{- end -}}
{{- if and (not (empty $bundleDigest)) (not (contains "<<rueck:" $bundleDigest)) -}}
{{- if not (regexMatch "^sha256:[0-9a-f]{64}$" $bundleDigest) -}}
{{- fail (printf "rueck.enterpriseBundleDigest %q must match ^sha256:[0-9a-f]{64}$" $bundleDigest) -}}
{{- end -}}
{{- else -}}
{{- $bundleDigest = "" -}}
{{- end -}}
{{- if not .rdsReady -}}
{{- "pending" -}}
{{- else -}}
{{- $migInput := printf "img=%s|scm=%s|sf=%s|ccm=%s|cf=%s|rev=%s|skv=%d" .imgDigest .schemaCm .schemaFile .catalogCm (.catalogFile | default "") .bundleRev .sealKeyVer -}}
{{- if and (not (empty .catalogCm)) (empty .catalogFile) -}}
{{- $migInput = printf "%s|mode=dir" $migInput -}}
{{- end -}}
{{- if $bundleDigest -}}
{{- $migInput = printf "%s|bd=%s" $migInput $bundleDigest -}}
{{- end -}}
{{- if $generation -}}
{{- $migInput = printf "%s|gen=%s" $migInput $generation -}}
{{- end -}}
{{- printf "sha256:%s" (sha256sum $migInput) -}}
{{- end -}}
{{- end -}}
