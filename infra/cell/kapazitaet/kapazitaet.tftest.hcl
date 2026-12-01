# A protection rule, so checked offline: a footprint above any limit of spec.kapazitaet is refused.
variables {
  kapazitaet = {
    vcpuJeInstanz = 4
    instanzen     = 3
    vcpuGesamt    = 8
    vcpu          = { "t4g.nano" = 2, "t4g.medium" = 2, "t4g.large" = 2, "m7i.xlarge" = 4, "m7i.2xlarge" = 8 }
  }
}

run "within_every_limit" {
  command = plan
  variables { rechner = [{ typen = ["t4g.large"], anzahl = 2 }, { typen = ["m7i.xlarge"], anzahl = 1 }] }
  assert {
    condition     = output.passt
    error_message = "8 vCPU on 3 instances fits the limits."
  }
}

run "too_many_instances" {
  command = plan
  variables { rechner = [{ typen = ["t4g.large"], anzahl = 4 }] }
  assert {
    condition     = !output.passt
    error_message = "4 instances exceed instanzen 3."
  }
}

run "too_many_vcpu" {
  command = plan
  variables { rechner = [{ typen = ["t4g.large"], anzahl = 1 }, { typen = ["m7i.xlarge"], anzahl = 2 }] }
  assert {
    condition     = !output.passt
    error_message = "10 vCPU exceed vcpuGesamt 8."
  }
}

run "type_above_vcpu_je_instanz" {
  command = plan
  variables { rechner = [{ typen = ["m7i.2xlarge"], anzahl = 1 }] }
  assert {
    condition     = !output.passt
    error_message = "8 vCPU in one instance exceed vcpuJeInstanz 4."
  }
}

run "type_not_listed" {
  command = plan
  variables { rechner = [{ typen = ["c7g.large"], anzahl = 1 }] }
  assert {
    condition     = !output.passt
    error_message = "A type without a vcpu entry is refused."
  }
}

run "managed_and_shared_pool_within_limit" {
  command = plan
  variables {
    kapazitaet = {
      vcpuJeInstanz = 4
      instanzen     = 6
      vcpuGesamt    = 16
      vcpu          = { "t4g.nano" = 2, "t4g.medium" = 2, "t4g.large" = 2, "m7i.xlarge" = 4 }
    }
    rechner = [{ typen = ["t4g.large"], anzahl = 1 }, { typen = ["t4g.medium"], anzahl = 1 }, { typen = ["t4g.nano"], anzahl = 1 }]
    pools   = { shared = "10" }
  }
  assert {
    condition     = output.passt
    error_message = "6 managed vCPU plus 10 shared pool vCPU equals vcpuGesamt 16."
  }
}

run "managed_and_shared_pool_exceeds_limit" {
  command = plan
  variables {
    kapazitaet = {
      vcpuJeInstanz = 4
      instanzen     = 6
      vcpuGesamt    = 16
      vcpu          = { "t4g.nano" = 2, "t4g.medium" = 2, "t4g.large" = 2, "m7i.xlarge" = 4 }
    }
    rechner = [{ typen = ["t4g.large"], anzahl = 1 }, { typen = ["t4g.medium"], anzahl = 1 }, { typen = ["t4g.nano"], anzahl = 1 }]
    pools   = { shared = "11" }
  }
  assert {
    condition     = !output.passt
    error_message = "6 managed vCPU plus 11 shared pool vCPU exceeds vcpuGesamt 16."
  }
}

run "managed_shared_and_sandboxed_pools_combined" {
  command = plan
  variables {
    kapazitaet = {
      vcpuJeInstanz = 4
      instanzen     = 6
      vcpuGesamt    = 16
      vcpu          = { "t4g.nano" = 2, "t4g.medium" = 2, "t4g.large" = 2, "m7i.xlarge" = 4 }
    }
    rechner = [{ typen = ["t4g.large"], anzahl = 1 }, { typen = ["t4g.medium"], anzahl = 1 }, { typen = ["t4g.nano"], anzahl = 1 }]
    pools   = { shared = "6", sandboxed = "4" }
  }
  assert {
    condition     = output.passt
    error_message = "6 managed + 6 shared + 4 sandboxed = 16 fits vcpuGesamt 16."
  }
}

run "managed_shared_and_sandboxed_pools_exceeds_limit" {
  command = plan
  variables {
    kapazitaet = {
      vcpuJeInstanz = 4
      instanzen     = 6
      vcpuGesamt    = 16
      vcpu          = { "t4g.nano" = 2, "t4g.medium" = 2, "t4g.large" = 2, "m7i.xlarge" = 4 }
    }
    rechner = [{ typen = ["t4g.large"], anzahl = 1 }, { typen = ["t4g.medium"], anzahl = 1 }, { typen = ["t4g.nano"], anzahl = 1 }]
    pools   = { shared = "6", sandboxed = "5" }
  }
  assert {
    condition     = !output.passt
    error_message = "6 managed + 6 shared + 5 sandboxed = 17 exceeds vcpuGesamt 16."
  }
}

run "pool_millicore_at_and_above_bound" {
  command = plan
  variables {
    rechner = [{ typen = ["t4g.large"], anzahl = 1 }]
    pools   = { shared = "6000m" }
  }
  assert {
    condition     = output.passt
    error_message = "2 managed + 6000m shared = 8 fits vcpuGesamt 8."
  }
}

run "pool_millicore_above_bound" {
  command = plan
  variables {
    rechner = [{ typen = ["t4g.large"], anzahl = 1 }]
    pools   = { shared = "6001m" }
  }
  assert {
    condition     = !output.passt
    error_message = "2 managed + 6001m shared exceeds vcpuGesamt 8."
  }
}

run "pool_zero_cpu_refused" {
  command = plan
  variables {
    rechner = [{ typen = ["t4g.large"], anzahl = 1 }]
    pools   = { shared = "0" }
  }
  assert {
    condition     = !output.passt && length(output.befunde) > 0
    error_message = "Zero pool CPU limit is refused."
  }
}

run "pool_non_numeric_cpu_refused" {
  command = plan
  variables {
    rechner = [{ typen = ["t4g.large"], anzahl = 1 }]
    pools   = { shared = "abc" }
  }
  assert {
    condition     = !output.passt && length(output.befunde) > 0
    error_message = "Non-numeric pool CPU limit is refused."
  }
}

run "pool_empty_cpu_refused" {
  command = plan
  variables {
    rechner = [{ typen = ["t4g.large"], anzahl = 1 }]
    pools   = { shared = "" }
  }
  assert {
    condition     = !output.passt && length(output.befunde) > 0
    error_message = "Empty pool CPU limit is refused."
  }
}

run "pool_null_cpu_refused" {
  command = plan
  variables {
    rechner = [{ typen = ["t4g.large"], anzahl = 1 }]
    pools   = { shared = null }
  }
  assert {
    condition     = !output.passt && length(output.befunde) > 0
    error_message = "Null pool CPU limit is refused without crashing."
  }
}

run "managed_shared_and_normen_prover_amd64_within_limit" {
  command = plan
  variables {
    kapazitaet = {
      vcpuJeInstanz = 4
      instanzen     = 6
      vcpuGesamt    = 16
      vcpu          = { "t4g.nano" = 2, "t4g.medium" = 2, "t4g.large" = 2, "m7i.xlarge" = 4 }
    }
    rechner = [{ typen = ["t4g.large"], anzahl = 1 }, { typen = ["t4g.medium"], anzahl = 1 }, { typen = ["t4g.nano"], anzahl = 1 }]
    pools   = { shared = "6", "normen-prover-amd64" = "4" }
  }
  assert {
    condition     = output.passt
    error_message = "6 managed + 6 shared + 4 normen-prover-amd64 = 16 fits vcpuGesamt 16."
  }
}

run "managed_shared_and_normen_prover_amd64_exceeds_limit" {
  command = plan
  variables {
    kapazitaet = {
      vcpuJeInstanz = 4
      instanzen     = 6
      vcpuGesamt    = 16
      vcpu          = { "t4g.nano" = 2, "t4g.medium" = 2, "t4g.large" = 2, "m7i.xlarge" = 4 }
    }
    rechner = [{ typen = ["t4g.large"], anzahl = 1 }, { typen = ["t4g.medium"], anzahl = 1 }, { typen = ["t4g.nano"], anzahl = 1 }]
    pools   = { shared = "7", "normen-prover-amd64" = "4" }
  }
  assert {
    condition     = !output.passt
    error_message = "6 managed + 7 shared + 4 normen-prover-amd64 = 17 exceeds vcpuGesamt 16."
  }
}

run "pool_vcpu_je_instanz_within_limit" {
  command = plan
  variables {
    kapazitaet = {
      vcpuJeInstanz = 4
      instanzen     = 6
      vcpuGesamt    = 16
      vcpu          = { "t4g.nano" = 2, "t4g.medium" = 2, "t4g.large" = 2, "m7i.xlarge" = 4 }
    }
    rechner              = [{ typen = ["t4g.large"], anzahl = 1 }]
    pools                = { "normen-prover-amd64" = "4" }
    pool_vcpu_je_instanz = { "normen-prover-amd64" = 4 }
  }
  assert {
    condition     = output.passt
    error_message = "4 vCPU per instance fits vcpuJeInstanz 4."
  }
}

run "pool_vcpu_je_instanz_exceeds_limit" {
  command = plan
  variables {
    kapazitaet = {
      vcpuJeInstanz = 2
      instanzen     = 6
      vcpuGesamt    = 16
      vcpu          = { "t4g.nano" = 2, "t4g.medium" = 2, "t4g.large" = 2 }
    }
    rechner              = [{ typen = ["t4g.large"], anzahl = 1 }]
    pools                = { "normen-prover-amd64" = "4" }
    pool_vcpu_je_instanz = { "normen-prover-amd64" = 4 }
  }
  assert {
    condition     = !output.passt && length(output.befunde) > 0
    error_message = "4 vCPU per instance exceeds vcpuJeInstanz 2."
  }
}
