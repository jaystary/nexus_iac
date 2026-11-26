{{- /* The node selector of every base workload that is not a DaemonSet: the managed node group system-ondemand, whose label
     EKS writes. A Stream's pod cannot select it: the layer's rule A1 admits a synced pod only with the selector of
     pools.shared or of its own pool (docs/SPEC.md 4.1, "Placement of the base"). */ -}}
{{- define "host.basis" -}}
eks.amazonaws.com/nodegroup: system-ondemand
{{- end -}}
