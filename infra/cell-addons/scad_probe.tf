# SCAD probe of Spec 25 "M0 · Begrenztes Messfenster nach Tag-Aktivierung" (AK-25-02): one labelled pod whose
# resource requests Billing must split onto this Cell's task. This root is its one declarative writer (Invariant 9) in
# disposable Cells; Cell 01's probe still comes from its script and moves with E14.14h.
locals {
  probe_namespace = "ledger-scad-probe"
  # SCAD turns these pod labels into the task key; the Cell label keeps other Cells' rows out of the check.
  probe_labels = merge(local.labels, { "fabrik.example.org/installation" = var.installation })
  alpine_pin   = one([for l in split("\n", file("${path.module}/../spiegel/images.txt")) : trimspace(l) if startswith(trimspace(l), "mirror.gcr.io/library/alpine:")])
  alpine_image = "${local.registry}/mirror.gcr.io/library/alpine@${regex("@(sha256:[0-9a-f]{64})$", local.alpine_pin)[0]}"
}

resource "kubernetes_namespace_v1" "scad_probe" {
  count = local.pilot ? 0 : 1
  metadata {
    name = local.probe_namespace
    labels = merge(local.probe_labels, {
      "pod-security.kubernetes.io/enforce"         = "restricted"
      "pod-security.kubernetes.io/enforce-version" = "v1.37"
    })
  }
}

resource "kubernetes_priority_class_v1" "scad_probe" {
  count = local.pilot ? 0 : 1
  metadata {
    name   = local.probe_namespace
    labels = local.probe_labels
  }
  value             = 0
  global_default    = false
  preemption_policy = "Never"
}

resource "kubernetes_service_account_v1" "scad_probe" {
  count = local.pilot ? 0 : 1
  metadata {
    name      = "scad-probe"
    namespace = kubernetes_namespace_v1.scad_probe[0].metadata[0].name
    labels    = local.probe_labels
  }
  automount_service_account_token = false
}

resource "kubernetes_network_policy_v1" "scad_probe_deny_all" {
  count = local.pilot ? 0 : 1
  metadata {
    name      = "deny-all"
    namespace = kubernetes_namespace_v1.scad_probe[0].metadata[0].name
    labels    = local.probe_labels
  }
  spec {
    pod_selector {}
    policy_types = ["Ingress", "Egress"]
  }
}

resource "kubernetes_resource_quota_v1" "scad_probe" {
  count = local.pilot ? 0 : 1
  metadata {
    name      = "single-probe"
    namespace = kubernetes_namespace_v1.scad_probe[0].metadata[0].name
    labels    = local.probe_labels
  }
  spec {
    # Room for the observer plus canary or measurement, never all three (Spec 25).
    hard = {
      "pods"             = "2"
      "requests.cpu"     = "500m"
      "requests.memory"  = "512Mi"
      "limits.cpu"       = "1"
      "limits.memory"    = "1Gi"
      "count/jobs.batch" = "2"
    }
  }
}

resource "kubernetes_job_v1" "scad_probe" {
  count = local.pilot ? 0 : 1
  metadata {
    name      = "scad-resource-requests"
    namespace = kubernetes_namespace_v1.scad_probe[0].metadata[0].name
    labels    = local.probe_labels
  }
  spec {
    parallelism             = 1
    completions             = 1
    active_deadline_seconds = 7800
    backoff_limit           = 0
    # shortcut: after the TTL a plan creates the Job again, i.e. a second two-hour measurement (Spec 25, decision on
    # TTL and drift); accepted while the probe lives only in disposable Cells, replaced by the E14.14 bootstrap app.
    ttl_seconds_after_finished = "86400"
    template {
      metadata {
        labels = local.probe_labels
      }
      spec {
        service_account_name             = kubernetes_service_account_v1.scad_probe[0].metadata[0].name
        automount_service_account_token  = false
        enable_service_links             = false
        restart_policy                   = "Never"
        termination_grace_period_seconds = 5
        # The class sets preemptionPolicy Never through priority admission; the pod field alone is not honoured.
        priority_class_name = kubernetes_priority_class_v1.scad_probe[0].metadata[0].name
        node_selector = {
          "kubernetes.io/arch"          = "arm64"
          "eks.amazonaws.com/nodegroup" = "system-ondemand"
        }
        security_context {
          run_as_non_root = true
          run_as_user     = 10000
          run_as_group    = 10000
          seccomp_profile {
            type = "RuntimeDefault"
          }
        }
        container {
          name              = "reservation"
          image             = local.alpine_image
          image_pull_policy = "IfNotPresent"
          command           = ["sleep", "7200"]
          resources {
            requests = { cpu = "250m", memory = "64Mi" }
            limits   = { cpu = "250m", memory = "64Mi" }
          }
          security_context {
            # Provider 3.4.0 sends an unset bool as false, and runAsNonRoot=false here overrides the pod (Pod Security refuses it).
            run_as_non_root            = true
            allow_privilege_escalation = false
            read_only_root_filesystem  = true
            capabilities {
              drop = ["ALL"]
            }
            seccomp_profile {
              type = "RuntimeDefault"
            }
          }
        }
      }
    }
  }
  # A two-hour sleep must not hold the add-on apply.
  wait_for_completion = false
}
