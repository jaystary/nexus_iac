# A protection rule, so checked offline: a footprint above any limit of spec.kapazitaet is refused.
variables {
  kapazitaet = {
    vcpuJeInstanz = 4
    instanzen     = 3
    vcpuGesamt    = 8
    vcpu          = { "t4g.large" = 2, "m7i.xlarge" = 4, "m7i.2xlarge" = 8 }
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
