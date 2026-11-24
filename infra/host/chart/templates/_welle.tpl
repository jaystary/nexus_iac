{{- /* Each object gets its sync wave from its kind, in every installation. A sync applies the lowest wave first, so a
     CRD exists before the objects of its kind (Argo CD waits for it to be Established and skips their dry run while the CRD
     is part of the same sync); the cascade of an installation with an end deletes the highest wave first and the next only
     once it is gone, so it removes what an operator acts on before what the operator needs. -3: namespaces and network policies, last of all and whatever wave an object names (a
     deleted allow policy cuts an operator off while a deny policy still stands); -2: what an operator runs with (CRDs,
     ServiceAccount, RBAC, ConfigMaps, Secrets, Services, classes); -1: admission (before its param ConfigMap), secret
     stores and Password generators (before their ServiceAccount, after their PushSecrets). Workloads and custom resources keep wave 0 or their own:
     a workload in a lower wave would hold the first sync until it is healthy. */ -}}
{{- define "welle.art" -}}
{{- $k := .kind | default "" -}}
{{- if or (eq $k "Namespace") (hasSuffix "NetworkPolicy" $k) -}}-3
{{- else if has $k (list "CustomResourceDefinition" "ServiceAccount" "ClusterRole" "ClusterRoleBinding" "Role" "RoleBinding" "ConfigMap" "Secret" "Service" "StorageClass" "VolumeSnapshotClass" "PriorityClass" "RuntimeClass" "CSIDriver" "PodDisruptionBudget" "ResourceQuota" "LimitRange") -}}-2
{{- else if has $k (list "ValidatingAdmissionPolicy" "ValidatingAdmissionPolicyBinding" "MutatingAdmissionPolicy" "MutatingAdmissionPolicyBinding" "ValidatingWebhookConfiguration" "MutatingWebhookConfiguration" "SecretStore" "ClusterSecretStore" "Password") -}}-1
{{- end -}}
{{- end -}}
{{- /* The text of one rendered file, each object with the wave of its kind. */ -}}
{{- define "welle.dokumente" -}}
{{- range $doc := regexSplit "(?m)^---[ \t]*$" . -1 }}
{{- $o := fromYaml $doc }}
{{- if and $o.kind (not $o.Error) }}
{{- $w := include "welle.art" $o }}
{{- $meta := $o.metadata | default dict }}
{{- $ann := $meta.annotations | default dict }}
{{- if and $w (or (eq $w "-3") (not (hasKey $ann "argocd.argoproj.io/sync-wave"))) }}
{{- $_ := set $ann "argocd.argoproj.io/sync-wave" $w }}
{{- $_ := set $meta "annotations" $ann }}
{{- $_ := set $o "metadata" $meta }}
{{- end }}
---
{{ toYaml $o }}
{{- else if regexMatch "(?m)^[^#\\s]" $doc }}
---
{{ $doc }}
{{- end }}
{{- end }}
{{- end -}}
