{{- /* Spec 11 "Abbau einer Cell", Spec 51 PushSecret: the deletionPolicy of the PushSecret of entry (list root namespace name).
     Delete only in a Cell with an end and only where no OpenTofu root declares the entry's container (cell.wurzelEintraege):
     that root removes container and value at its destroy and may still read the value there (the Keycloak login of the
     Zentrale), so the PushSecret never deletes it first. Same file in blaupause/factory-host. */ -}}
{{- define "eintrag.loeschen" -}}
{{- $root := index . 0 -}}
{{- if and $root.Values.installation.wegwerf (not (has (printf "%s/%s" (index . 1) (index . 2)) ($root.Values.installation.wurzelEintraege | default list))) -}}
Delete
{{- else -}}
None
{{- end -}}
{{- end -}}
{{- /* "true" when the PushSecret of at least one entry (list root namespace name...) deletes: only then does its SecretStore
     delete without recovery window. */ -}}
{{- define "eintrag.speicherLoescht" -}}
{{- $root := index . 0 -}}
{{- $ns := index . 1 -}}
{{- range $name := slice . 2 -}}
{{- if eq (include "eintrag.loeschen" (list $root $ns $name)) "Delete" }}true{{ end -}}
{{- end -}}
{{- end -}}
