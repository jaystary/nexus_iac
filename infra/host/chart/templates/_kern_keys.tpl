{{- /* Single canonical Cell key-list JSON builder shared by vorlagen/core/trust-keys.yaml
     (ConfigMap/core/nexus-kernel-trust-keys, decoupled from enterprise.generated.yaml and mounted via trustKeys.configMap)
     and vorlagen/workspaces/kernel-key-list.yaml (ConfigMap/nexus-cell-key-list for workspace-controller).
     Enforces defense-in-depth key hygiene across both KMS and static keyList modes (refusing example*,
     synthetic/test key IDs, synthetic: true markers, non-ed25519 schemes, uppercase or denylisted RFC 8032 /
     small-order torsion / trivial-seed / committed synthetic public keys, duplicate public keys, unknown/duplicate/mixed
     rule-release/witness/key-authority kinds, invalid calendar dates or until <= from or revokedAfter < from,
     non-disjoint rule-release ownerTeam custody, unpinned key-authority declarations without
     derived.controllerSupportsKeyAuthority: true, and invalid/non-quorum key-authority custody). Verifies
     spec.core.keyList.digest against the raw input list, preserves ownerTeam, hardwareBacked, and optional ownerRole on
     wire JSON for dedicated key-authority keys (required by kernel verify_hardware_quorum, Issues #187, #188) while
     keeping custody-only ownerTeam stripped on non-key-authority keys (preserving revokedAfter and witness), and returns
     canonical JSON. */ -}}
{{- define "kern.keyListJson" -}}
{{- $core := .Values.spec.core -}}
{{- $signer := $core.signer | default dict -}}
{{- $isKms := $signer.kms | default false -}}
{{- $instTyp := .Values.spec.typ | default "" -}}
{{- $derived := .Values.derived | default dict -}}
{{- $controllerSupportsKA := false -}}
{{- if hasKey $derived "controllerSupportsKeyAuthority" -}}
  {{- if not (kindIs "bool" $derived.controllerSupportsKeyAuthority) -}}
    {{- fail "derived.controllerSupportsKeyAuthority must be a boolean" -}}
  {{- end -}}
  {{- $controllerSupportsKA = $derived.controllerSupportsKeyAuthority -}}
{{- end -}}
{{- $allowStaging := false -}}
{{- if hasKey $core "allowStagingSyntheticKeys" -}}
  {{- if not (kindIs "bool" $core.allowStagingSyntheticKeys) -}}
    {{- fail "spec.core.allowStagingSyntheticKeys must be a boolean" -}}
  {{- end -}}
  {{- if $core.allowStagingSyntheticKeys -}}
    {{- if eq $instTyp "prod" -}}
      {{- fail "spec.core.allowStagingSyntheticKeys: true is forbidden when spec.typ is 'prod' (Issue #136)" -}}
    {{- end -}}
    {{- if not (or (eq $instTyp "bau") (eq $instTyp "exp")) -}}
      {{- fail (printf "spec.core.allowStagingSyntheticKeys: true requires spec.typ in (bau, exp), got %q" $instTyp) -}}
    {{- end -}}
    {{- $allowStaging = true -}}
  {{- end -}}
{{- end -}}
{{- $validIdRe := "^[A-Za-z0-9]([A-Za-z0-9._:/-]{0,126}[A-Za-z0-9])?$" -}}
{{- $alwaysBadIdRe := "(?i)^example|//|/\\.|\\./|::" -}}
{{- $badIdRe := "(?i)^example|//|/\\.|\\./|::|(?:^|[-:/._])(?:test|testing|tst|dev|demo|mock|fake|synthetic|dummy|sandbox|fixture)s?[0-9]*(?:$|[-:/._])|dev[-_]?key|local[-_]?dev" -}}
{{- $ownerTeamRe := "^[A-Za-z0-9]([A-Za-z0-9._-]{0,62}[A-Za-z0-9])?$" -}}
{{- $rfc3339ZRe := "^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\\.[0-9]{1,9})?Z$" -}}
{{- $allowedKinds := list "gate" "fact-block" "checkpoint" "report" "statement" "rule-release" "witness" "key-authority" -}}
{{- $coreBannedPubs := list
  "0000000000000000000000000000000000000000000000000000000000000000"
  "0100000000000000000000000000000000000000000000000000000000000000"
  "c7176a703d4dd84fba3c0b760d10670f2a2053fa2c39ccc64ec7fd7792ac037a"
  "26e8958fc2b227b045c3f489f2ef98f0d5dfac05d3c63339b13802886d53fc05"
  "ecffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f"
  "26e8958fc2b227b045c3f489f2ef98f0d5dfac05d3c63339b13802886d53fc85"
  "0000000000000000000000000000000000000000000000000000000000000080"
  "c7176a703d4dd84fba3c0b760d10670f2a2053fa2c39ccc64ec7fd7792ac03fa"
  "3b6a27bcceb6a42d62a3a8d02a6f0d73653215771de243a63ac048a18b59da29"
  "8a88e3dd7409f195fd52db2d3cba5d72ca6709bf1d94121bf3748801b40f6f5c"
  "69b86c57a37e5888c4b11525008b18a331f0a69d0b1a9cf3a159f47b7d53a1d2"
  "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"
  "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c"
  "fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025"
  "278117fc144c72340f67d0f2316e8386ceffbf2b2428c9c51fef7c597f1d426e"
  "ec172b93ad5e563bf4932c70e1245034c35467ef2efd4d64ebf819683467e2bf"
  "f372a6b2eb59ed0aa67b247394c25fbf9fd54ea5f3710ae09e1d4d444755a46c"
  "f430e5b52b193f69bc770315ea686e94a5fcc7237c70c296443cc8f1d8d5fbaf"
-}}
{{- $stagingSyntheticPubs := list
  "2e87aa80b909a247f2603207bf543b622694ba75e91ecb6028e3fd78807ee85b"
  "3e7d5a46937aebc08e274c6b30b27c801adca647fcc3fb77ee909c7533cff351"
  "985693de8dcbf05fd3f8cf4fcbf0cdda93869158fa6e3cdf32453ecf4c173e6a"
  "6fe307ea165bb2f7a2a004d3cbfdc25aec868a1005843ed1d16033ff3d7cd80e"
  "b1e8c83a6f2061b3700daa6074cf43ad79c8f28bb10a77ef91e22d37d632ca42"
  "a3028711be24ee0d044229d9cbb68b6c70bcb3c98e414ca83aca9299bf7eb697"
  "28993ae229fb0347ef9bd73c1959ae5a5646cd42be0f8ba4993f0c719cb7c458"
  "634102b32ef31cc389bb0a5c95abd3309dd7f64f0347facac2e90c75b940f95f"
  "01a67117201bc53441de4db50040af50fd7f6ccac4a30b81f3630d24482e7ff6"
  "46c84e96867d8da8bf720f16cfa1de3ca319250e7bae894415b41f8bb994940c"
  "0eddbda121b5cb7e77dc9708e204b7cf98ff15d2a19ad27bc2271a75ccc67a80"
  "7436a0df1d9be970154d03df4ed9527e58f7787db0c13868936c5a050415278f"
  "97d689c9306ab3a1d6db795227e7cdaf4a21b9e1b1b74c3635bdd0635e377ac4"
  "b34e225a0e931a4543edc4dd36c8a7a36a62199f1825a703652af8b4546d0a34"
  "5686dbc525fa3ff5d7d89710fb438f2d6d54ad367207bfcc7f9f708800681da0"
  "0431959508cc22af66431884fb2b8c9a5f4098f3e703c89e1849ca84caf133dd"
  "0a3f5895f554d6b6b781ad1944c56811fa19de1d2becbd3afd82a45eceb305d2"
-}}
{{- $bannedPubs := concat $coreBannedPubs $stagingSyntheticPubs -}}
{{- $keys := list -}}
{{- $seen := dict -}}
{{- $seenPub := dict -}}
{{- $byId := dict -}}
{{- $rrKeys := list -}}
{{- $kaKeys := list -}}
{{- $wait := "" -}}
{{- if $isKms -}}
  {{- $pub := .Values.rueck.kernSignerPublicKey | default "<<rueck:kernSignerPublicKey>>" -}}
  {{- if contains "<<rueck:" $pub -}}
    {{- $wait = $pub -}}
  {{- else -}}
    {{- if or (not (kindIs "string" $pub)) (not (regexMatch "^[0-9a-f]{64}$" $pub)) (has $pub $bannedPubs) -}}
      {{- fail (printf "rueck.kernSignerPublicKey must be a non-zero 64-char lowercase hex Ed25519 key (not denylisted), got %q" (toString $pub)) -}}
    {{- end -}}
    {{- $keyId := required "spec.core.signer.key is required for KMS signing" $signer.key -}}
    {{- if or (not (kindIs "string" $keyId)) (not (regexMatch $validIdRe $keyId)) (regexMatch $badIdRe $keyId) -}}
      {{- fail (printf "spec.core.signer.key %q must not start with example- or use a synthetic/test identifier" (toString $keyId)) -}}
    {{- end -}}
    {{- $kinds := $signer.kinds | default (list "gate" "checkpoint" "report") -}}
    {{- if or (not (has "gate" $kinds)) (not (has "checkpoint" $kinds)) (not (has "report" $kinds)) -}}
      {{- fail (printf "spec.core.signer.kinds for KMS key %q must include gate, checkpoint, and report" $keyId) -}}
    {{- end -}}
    {{- if or (has "rule-release" $kinds) (has "witness" $kinds) -}}
      {{- fail (printf "spec.core.signer.kinds for KMS key %q must not include rule-release or witness" $keyId) -}}
    {{- end -}}
    {{- if has "key-authority" $kinds -}}
      {{- fail (printf "spec.core.signer.kinds for KMS key %q must not include key-authority" $keyId) -}}
    {{- end -}}
    {{- $from := $signer.from | default "1970-01-01T00:00:00Z" -}}
    {{- $kmsEntry := dict "id" $keyId "scheme" "ed25519" "public" $pub "kinds" $kinds "from" $from -}}
    {{- if $signer.until -}}
      {{- $_ := set $kmsEntry "until" $signer.until -}}
    {{- end -}}
    {{- $keys = append $keys $kmsEntry -}}
    {{- $_ := set $seen $keyId true -}}
    {{- $_ := set $seenPub $pub $keyId -}}
  {{- end -}}
{{- else if not $core.keyList -}}
  {{- if $signer.endpoint -}}
    {{- fail "spec.core.keyList is required when spec.core.signer.endpoint is set" -}}
  {{- else -}}
    {{- $wait = "<<rueck:kernSignerPublicKey>>" -}}
  {{- end -}}
{{- end -}}
{{- if $wait -}}
  {{- $wait -}}
{{- else -}}
  {{- if $core.keyList -}}
    {{- $rawJson := $core.keyList.list | toJson -}}
    {{- $rawGot := printf "sha256:%s" ($rawJson | sha256sum) -}}
    {{- if ne $rawGot $core.keyList.digest -}}
      {{- fail (printf "spec.core.keyList.digest (%s) does not match canonical JSON sha256 (%s)" $core.keyList.digest $rawGot) -}}
    {{- end -}}
    {{- range $k := $core.keyList.list.keys -}}
      {{- if or (not (hasKey $k "id")) (not (kindIs "string" $k.id)) (not (regexMatch $validIdRe $k.id)) -}}
        {{- fail (printf "spec.core.keyList.list.keys id %v must be a valid ASCII key identifier (max 128 chars)" $k.id) -}}
      {{- end -}}
      {{- if and (hasKey $k "synthetic") (ne $k.synthetic false) (not (kindIs "invalid" $k.synthetic)) -}}
        {{- fail (printf "spec.core.keyList.list.keys entry %q must not set synthetic key marker" $k.id) -}}
      {{- end -}}
      {{- if or (not (hasKey $k "scheme")) (not (kindIs "string" $k.scheme)) (ne $k.scheme "ed25519") -}}
        {{- fail (printf "spec.core.keyList.list.keys entry %q scheme must be 'ed25519'" $k.id) -}}
      {{- end -}}
      {{- if or (not (hasKey $k "from")) (not (kindIs "string" $k.from)) (not (regexMatch $rfc3339ZRe $k.from)) -}}
        {{- fail (printf "spec.core.keyList.list.keys entry %q from %v must be a strict UTC RFC 3339 timestamp with Z" $k.id $k.from) -}}
      {{- end -}}
      {{- $kFromDt := toDate "2006-01-02T15:04:05.999999999Z07:00" $k.from -}}
      {{- if and $kFromDt.IsZero (not (regexMatch "^0001-01-01T00:00:00(\\.0+)?Z$" $k.from)) -}}
        {{- fail (printf "spec.core.keyList.list.keys entry %q has unparseable from timestamp %q" $k.id $k.from) -}}
      {{- end -}}
      {{- if hasKey $k "until" -}}
        {{- if or (not (kindIs "string" $k.until)) (not (regexMatch $rfc3339ZRe $k.until)) -}}
          {{- fail (printf "spec.core.keyList.list.keys entry %q until %v must be a strict UTC RFC 3339 timestamp with Z" $k.id $k.until) -}}
        {{- end -}}
        {{- $kUntilDt := toDate "2006-01-02T15:04:05.999999999Z07:00" $k.until -}}
        {{- if and $kUntilDt.IsZero (not (regexMatch "^0001-01-01T00:00:00(\\.0+)?Z$" $k.until)) -}}
          {{- fail (printf "spec.core.keyList.list.keys entry %q has unparseable until timestamp %q" $k.id $k.until) -}}
        {{- end -}}
        {{- if le $kUntilDt.UnixMilli $kFromDt.UnixMilli -}}
          {{- fail (printf "spec.core.keyList.list.keys entry %q until (%s) must be after from (%s)" $k.id $k.until $k.from) -}}
        {{- end -}}
      {{- end -}}
      {{- if hasKey $k "revokedAfter" -}}
        {{- if or (not (kindIs "string" $k.revokedAfter)) (not (regexMatch $rfc3339ZRe $k.revokedAfter)) -}}
          {{- fail (printf "spec.core.keyList.list.keys entry %q revokedAfter %v must be a strict UTC RFC 3339 timestamp with Z" $k.id $k.revokedAfter) -}}
        {{- end -}}
        {{- $kRevDt := toDate "2006-01-02T15:04:05.999999999Z07:00" $k.revokedAfter -}}
        {{- if and $kRevDt.IsZero (not (regexMatch "^0001-01-01T00:00:00(\\.0+)?Z$" $k.revokedAfter)) -}}
          {{- fail (printf "spec.core.keyList.list.keys entry %q has unparseable revokedAfter timestamp %q" $k.id $k.revokedAfter) -}}
        {{- end -}}
        {{- if lt $kRevDt.UnixMilli $kFromDt.UnixMilli -}}
          {{- fail (printf "spec.core.keyList.list.keys entry %q revokedAfter (%s) must be at or after from (%s)" $k.id $k.revokedAfter $k.from) -}}
        {{- end -}}
      {{- end -}}
      {{- if or (not (hasKey $k "kinds")) (not (kindIs "slice" $k.kinds)) (eq (len $k.kinds) 0) -}}
        {{- fail (printf "spec.core.keyList.list.keys entry %q must declare a non-empty kinds list" $k.id) -}}
      {{- end -}}
      {{- $seenEntryKinds := dict -}}
      {{- range $kd := $k.kinds -}}
        {{- if or (not (kindIs "string" $kd)) (not (has $kd $allowedKinds)) -}}
          {{- fail (printf "spec.core.keyList.list.keys entry %q declares unknown kind %v" $k.id $kd) -}}
        {{- end -}}
        {{- if hasKey $seenEntryKinds $kd -}}
          {{- fail (printf "spec.core.keyList.list.keys entry %q duplicates kind %q" $k.id $kd) -}}
        {{- end -}}
        {{- $_ := set $seenEntryKinds $kd true -}}
      {{- end -}}
      {{- if has "witness" $k.kinds -}}
        {{- if gt (len $k.kinds) 1 -}}
          {{- fail (printf "spec.core.keyList.list.keys entry %q must not mix witness with other kinds" $k.id) -}}
        {{- end -}}
      {{- end -}}
      {{- $hasKA := has "key-authority" $k.kinds -}}
      {{- if $hasKA -}}
        {{- if gt (len $k.kinds) 1 -}}
          {{- fail (printf "spec.core.keyList.list.keys entry %q must not mix key-authority with other kinds" $k.id) -}}
        {{- end -}}
        {{- if not $controllerSupportsKA -}}
          {{- fail "spec.core.keyList 'key-authority' keys are refused until layer-contract/PIN.json sets controllerKeyAuthority: true (derived.controllerSupportsKeyAuthority must be true; Issue #187)" -}}
        {{- end -}}
      {{- end -}}
      {{- $isPureKA := and (eq (len $k.kinds) 1) $hasKA -}}
      {{- $isPureRR := and (eq (len $k.kinds) 1) (has "rule-release" $k.kinds) -}}
      {{- $stagingExempt := and $allowStaging $isPureRR -}}
      {{- if regexMatch $alwaysBadIdRe $k.id -}}
        {{- fail (printf "spec.core.keyList.list.keys id %q must not start with example- or use delimiter anomalies" $k.id) -}}
      {{- end -}}
      {{- if and (not $stagingExempt) (regexMatch $badIdRe $k.id) -}}
        {{- fail (printf "spec.core.keyList.list.keys id %q must not start with example- or use a synthetic/test identifier" $k.id) -}}
      {{- end -}}
      {{- $entryBannedPubs := $bannedPubs -}}
      {{- if $stagingExempt -}}
        {{- $entryBannedPubs = $coreBannedPubs -}}
      {{- end -}}
      {{- if or (not (hasKey $k "public")) (not (kindIs "string" $k.public)) (not (regexMatch "^[0-9a-f]{64}$" $k.public)) (has $k.public $entryBannedPubs) -}}
        {{- fail (printf "spec.core.keyList.list.keys entry %q uses an invalid or denylisted synthetic/RFC 8032 public key" $k.id) -}}
      {{- end -}}
      {{- if hasKey $seen $k.id -}}
        {{- fail (printf "spec.core.keyList.list.keys duplicates key id %q" $k.id) -}}
      {{- end -}}
      {{- if hasKey $seenPub $k.public -}}
        {{- fail (printf "spec.core.keyList.list.keys entry %q duplicates public key of %q" $k.id (index $seenPub $k.public)) -}}
      {{- end -}}
      {{- if hasKey $k "ownerTeam" -}}
        {{- if or (not (kindIs "string" $k.ownerTeam)) (eq (trim $k.ownerTeam) "") (ne $k.ownerTeam (trim $k.ownerTeam)) (not (regexMatch $ownerTeamRe $k.ownerTeam)) (regexMatch $badIdRe $k.ownerTeam) -}}
          {{- fail (printf "spec.core.keyList.list.keys entry %q has invalid or synthetic ownerTeam %q" $k.id (toString $k.ownerTeam)) -}}
        {{- end -}}
      {{- end -}}
      {{- if hasKey $k "ownerRole" -}}
        {{- if or (not (kindIs "string" $k.ownerRole)) (eq (trim $k.ownerRole) "") (ne $k.ownerRole (trim $k.ownerRole)) (not (regexMatch $ownerTeamRe $k.ownerRole)) (regexMatch $badIdRe $k.ownerRole) -}}
          {{- fail (printf "spec.core.keyList.list.keys entry %q has invalid or synthetic ownerRole %q" $k.id (toString $k.ownerRole)) -}}
        {{- end -}}
      {{- end -}}
      {{- if hasKey $k "hardwareBacked" -}}
        {{- if not (kindIs "bool" $k.hardwareBacked) -}}
          {{- fail (printf "spec.core.keyList.list.keys entry %q hardwareBacked must be a boolean" $k.id) -}}
        {{- end -}}
      {{- end -}}
      {{- if $isPureKA -}}
        {{- if or (not (hasKey $k "hardwareBacked")) (ne $k.hardwareBacked true) -}}
          {{- fail (printf "spec.core.keyList.list.keys key-authority key %q requires hardwareBacked: true" $k.id) -}}
        {{- end -}}
        {{- if not (hasKey $k "ownerTeam") -}}
          {{- fail (printf "spec.core.keyList.list.keys key-authority key %q requires ownerTeam" $k.id) -}}
        {{- end -}}
        {{- $kaKeys = append $kaKeys $k -}}
      {{- else -}}
        {{- if hasKey $k "hardwareBacked" -}}
          {{- fail (printf "spec.core.keyList.list.keys entry %q hardwareBacked is only permitted on key-authority keys" $k.id) -}}
        {{- end -}}
        {{- if hasKey $k "ownerRole" -}}
          {{- fail (printf "spec.core.keyList.list.keys entry %q ownerRole is only permitted on key-authority keys" $k.id) -}}
        {{- end -}}
      {{- end -}}
      {{- if has "rule-release" $k.kinds -}}
        {{- if gt (len $k.kinds) 1 -}}
          {{- fail (printf "spec.core.keyList.list.keys entry %q must not mix rule-release with other kinds" $k.id) -}}
        {{- end -}}
        {{- $rrKeys = append $rrKeys $k -}}
      {{- end -}}
      {{- $_ := set $seen $k.id true -}}
      {{- $_ := set $seenPub $k.public $k.id -}}
      {{- $_ := set $byId $k.id $k -}}
      {{- $wire := omit $k "ownerTeam" "ownerRole" "synthetic" -}}
      {{- if $isPureKA -}}
        {{- $wire = omit $k "synthetic" -}}
      {{- end -}}
      {{- $keys = append $keys $wire -}}
    {{- end -}}
  {{- end -}}
  {{- if and (ge (len $rrKeys) 2) (not $allowStaging) -}}
    {{- $rrTeams := dict -}}
    {{- range $rk := $rrKeys -}}
      {{- $team := trim (toString ($rk.ownerTeam | default "")) -}}
      {{- if eq $team "" -}}
        {{- fail (printf "spec.core.keyList.list.keys rule-release key %q requires ownerTeam when >= 2 rule-release keys are declared" $rk.id) -}}
      {{- end -}}
      {{- $normTeam := lower $team -}}
      {{- $fromDt := toDate "2006-01-02T15:04:05.999999999Z07:00" $rk.from -}}
      {{- $rFrom := $fromDt.UnixMilli -}}
      {{- $rEnd := 0 -}}
      {{- $rHasEnd := false -}}
      {{- if $rk.until -}}
        {{- $untilDt := toDate "2006-01-02T15:04:05.999999999Z07:00" $rk.until -}}
        {{- $rEnd = $untilDt.UnixMilli -}}
        {{- $rHasEnd = true -}}
      {{- end -}}
      {{- if $rk.revokedAfter -}}
        {{- $revDt := toDate "2006-01-02T15:04:05.999999999Z07:00" $rk.revokedAfter -}}
        {{- if or (not $rHasEnd) (lt $revDt.UnixMilli $rEnd) -}}
          {{- $rEnd = $revDt.UnixMilli -}}
          {{- $rHasEnd = true -}}
        {{- end -}}
      {{- end -}}
      {{- range $prev := (index $rrTeams $normTeam | default list) -}}
        {{- $overlaps := true -}}
        {{- if and $rHasEnd (le $rEnd $prev.from) -}}
          {{- $overlaps = false -}}
        {{- end -}}
        {{- if and $prev.hasEnd (le $prev.end $rFrom) -}}
          {{- $overlaps = false -}}
        {{- end -}}
        {{- if $overlaps -}}
          {{- fail (printf "spec.core.keyList.list.keys rule-release key %q shares ownerTeam %q with overlapping key %q" $rk.id $team $prev.id) -}}
        {{- end -}}
      {{- end -}}
      {{- $curList := index $rrTeams $normTeam | default list -}}
      {{- $curList = append $curList (dict "id" $rk.id "from" $rFrom "hasEnd" $rHasEnd "end" $rEnd) -}}
      {{- $_ := set $rrTeams $normTeam $curList -}}
    {{- end -}}
    {{- if lt (len $rrTeams) 2 -}}
      {{- fail "spec.core.keyList.list.keys rule-release quorum >= 2 requires at least 2 distinct ownerTeam values" -}}
    {{- end -}}
  {{- end -}}
  {{- if gt (len $kaKeys) 0 -}}
    {{- $kaTeams := dict -}}
    {{- range $kk := $kaKeys -}}
      {{- $team := toString $kk.ownerTeam -}}
      {{- $normTeam := lower $team -}}
      {{- if hasKey $kaTeams $normTeam -}}
        {{- $prev := index $kaTeams $normTeam -}}
        {{- if ne $prev.raw $team -}}
          {{- fail (printf "spec.core.keyList.list.keys key-authority key %q ownerTeam %q collides case-insensitively with %q (%q); use exact consistent spelling" $kk.id $team $prev.id $prev.raw) -}}
        {{- end -}}
      {{- else -}}
        {{- $_ := set $kaTeams $normTeam (dict "raw" $team "id" $kk.id) -}}
      {{- end -}}
    {{- end -}}
    {{- if lt (len $kaTeams) 2 -}}
      {{- fail "spec.core.keyList.list.keys key-authority quorum requires at least 2 distinct ownerTeam values" -}}
    {{- end -}}
  {{- end -}}
  {{- if gt (len $keys) 64 -}}
    {{- fail (printf "merged kernel key list has %d keys (max 64)" (len $keys)) -}}
  {{- end -}}
  {{- if and (not $isKms) $signer.endpoint -}}
    {{- if regexMatch $badIdRe ($signer.key | default "") -}}
      {{- fail (printf "spec.core.signer.key %q must not start with example- or use a synthetic/test identifier" $signer.key) -}}
    {{- end -}}
    {{- $sEntry := index $byId $signer.key -}}
    {{- if not $sEntry -}}
      {{- fail (printf "spec.core.signer.key %q is not present in spec.core.keyList.list.keys" $signer.key) -}}
    {{- end -}}
    {{- if or (not (has "gate" $sEntry.kinds)) (not (has "checkpoint" $sEntry.kinds)) (not (has "report" $sEntry.kinds)) -}}
      {{- fail (printf "spec.core.signer.key %q must include gate, checkpoint, and report kinds in spec.core.keyList.list.keys" $signer.key) -}}
    {{- end -}}
    {{- if has "witness" $sEntry.kinds -}}
      {{- fail (printf "spec.core.signer.key %q must not hold kind 'witness' in spec.core.keyList.list.keys" $signer.key) -}}
    {{- end -}}
    {{- if has "key-authority" $sEntry.kinds -}}
      {{- fail (printf "spec.core.signer.key %q must not hold kind 'key-authority' in spec.core.keyList.list.keys" $signer.key) -}}
    {{- end -}}
  {{- end -}}
  {{- dict "keys" $keys | toJson -}}
{{- end -}}
{{- end -}}
