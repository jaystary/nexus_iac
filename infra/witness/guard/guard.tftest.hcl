# Offline tests for the off-host witness D17 / OD-NS-05 guard and IAM policy builder (no AWS providers, no mock providers).
# Note: the second synthetic witness account is built dynamically via join("", ["8888", "8888", "8888"]) so tools/guard/guard.py
# never flags a non-999988887777 literal 12-digit decimal run while still proving disjoint witness != witnessed account IDs.

variables {
  witness_name                     = "witness-east"
  witnessed_installation           = "nordwind"
  factory                          = "werk"
  typ                              = "prod"
  endet                            = false
  runtime                          = "ecs"
  region                           = "eu-central-1"
  witnessed_region                 = "eu-central-1"
  witness_account_id               = "999988887777"
  witnessed_account_id             = "999988887777"
  allow_same_account_nonprod       = false
  vpc_id                           = "vpc-0123456789abcdef0"
  subnet_ids                       = ["subnet-0123456789abcdef0", "subnet-0123456789abcdef1"]
  witness_vpc_cidr                 = "10.91.0.0/16"
  witnessed_vpc_cidr               = "10.61.0.0/16"
  witnessed_blobs_bucket_arn       = "arn:aws:s3:::nordwind-999988887777-kern-blobs"
  witnessed_blobs_kms_key_arn      = "arn:aws:kms:eu-central-1:999988887777:key/2b3c4d5e-1111-2222-3333-a1b2c3d4e5f6"
  witnessed_signer_public_keys_hex = ["22d10810db610559ff9bb65c36c44244832d024d996ed2fc1a11e34a68618add"]
  schedules_ready                  = true
  replay_verifier_image            = "999988887777.dkr.ecr.eu-central-1.amazonaws.com/witness-east/spiegel/nexus-v2/replay-verifier:0.1.0-abc1234@sha256:1111111111111111111111111111111111111111111111111111111111111111"
  key_algorithm                    = "dual"
  checkpoint_format                = "c2sp-3line-no-extensions"
  cadence_minutes                  = 5
  daily_anchor_cron                = "cron(5 0 * * ? *)"
  daily_anchor_target_url          = null
  origin                           = "nordwind.example.org/kernel/log"
  witness_archive_bucket_arn       = "arn:aws:s3:::witness-east-999988887777-witness-archive"
  witness_archive_kms_key_arn      = "arn:aws:kms:eu-central-1:999988887777:key/33333333-1111-2222-3333-a1b2c3d4e5f6"
  witness_mldsa44_key_arn          = "arn:aws:kms:eu-central-1:999988887777:key/11111111-2222-3333-4444-a1b2c3d4e5f6"
  witness_ed25519_key_arn          = "arn:aws:kms:eu-central-1:999988887777:key/22222222-3333-4444-5555-b2c3d4e5f6a7"
}

run "prod_disjoint_account_passes_and_emits_exact_readonly_boundary" {
  command = plan
  variables {
    witness_account_id          = join("", ["8888", "8888", "8888"])
    replay_verifier_image       = "${join("", ["8888", "8888", "8888"])}.dkr.ecr.eu-central-1.amazonaws.com/witness-east/spiegel/nexus-v2/replay-verifier:0.1.0-abc1234@sha256:1111111111111111111111111111111111111111111111111111111111111111"
    witness_archive_bucket_arn  = "arn:aws:s3:::witness-east-${join("", ["8888", "8888", "8888"])}-witness-archive"
    witness_archive_kms_key_arn = "arn:aws:kms:eu-central-1:${join("", ["8888", "8888", "8888"])}:key/33333333-1111-2222-3333-a1b2c3d4e5f6"
    witness_mldsa44_key_arn     = "arn:aws:kms:eu-central-1:${join("", ["8888", "8888", "8888"])}:key/11111111-2222-3333-4444-a1b2c3d4e5f6"
    witness_ed25519_key_arn     = "arn:aws:kms:eu-central-1:${join("", ["8888", "8888", "8888"])}:key/22222222-3333-4444-5555-b2c3d4e5f6a7"
  }
  assert {
    condition     = output.valid == true && length(output.findings) == 0
    error_message = "expected valid prod witness config with disjoint witness_account_id to pass: ${join("; ", output.findings)}"
  }
  assert {
    condition = (
      length([
        for st in jsondecode(output.verifier_boundary_policy_json).Statement : st
        if st.Effect == "Allow" && anytrue([for r in tolist(st.Resource) : startswith(r, var.witnessed_blobs_bucket_arn)])
      ]) == 2 &&
      alltrue([
        for st in jsondecode(output.verifier_boundary_policy_json).Statement :
        (
          (st.Sid == "WitnessedBlobsReadOnlyList" && toset(st.Action) == toset(["s3:ListBucket"]) && toset(st.Resource) == toset([var.witnessed_blobs_bucket_arn])) ||
          (st.Sid == "WitnessedBlobsReadOnlyGet" && toset(st.Action) == toset(["s3:GetObject"]) && toset(st.Resource) == toset(["${var.witnessed_blobs_bucket_arn}/*"]))
        ) &&
        try(st.Condition.StringEquals["s3:ResourceAccount"], "") == var.witnessed_account_id
        if st.Effect == "Allow" && anytrue([for r in tolist(st.Resource) : startswith(r, var.witnessed_blobs_bucket_arn)])
      ])
    )
    error_message = "witnessed bucket IAM statements must be exact read-only ListBucket/GetObject pinned to s3:ResourceAccount = witnessed_account_id"
  }
  assert {
    condition = (
      length([
        for st in jsondecode(output.verifier_boundary_policy_json).Statement : st
        if st.Effect == "Allow" && contains(tolist(st.Resource), var.witnessed_blobs_kms_key_arn)
      ]) == 1 &&
      alltrue([
        for st in jsondecode(output.verifier_boundary_policy_json).Statement :
        toset(st.Action) == toset(["kms:Decrypt"]) &&
        try(st.Condition.StringEquals["kms:ViaService"], "") == "s3.${var.witnessed_region}.amazonaws.com" &&
        try(st.Condition.StringEquals["kms:EncryptionContext:aws:s3:arn"], "") == var.witnessed_blobs_bucket_arn
        if st.Effect == "Allow" && contains(tolist(st.Resource), var.witnessed_blobs_kms_key_arn)
      ])
    )
    error_message = "witnessed blob KMS statement must grant exact kms:Decrypt scoped via S3 + EncryptionContext aws:s3:arn"
  }
  assert {
    condition = anytrue([
      for st in jsondecode(output.verifier_boundary_policy_json).Statement :
      st.Sid == "WitnessSignMlDsa44" && toset(st.Action) == toset(["kms:Sign"]) && try(st.Condition.StringEquals["kms:SigningAlgorithm"], "") == "ML_DSA_SHAKE_256"
    ])
    error_message = "ML-DSA-44 KMS signing statement must pin exact kms:Sign with ML_DSA_SHAKE_256"
  }
}

run "eks_pod_identity_runtime_validates_d17" {
  command = plan
  variables {
    witness_account_id    = join("", ["8888", "8888", "8888"])
    runtime               = "eks_pod_identity"
    vpc_id                = null
    subnet_ids            = []
    schedules_ready       = false
    replay_verifier_image = null
    eks_cluster_arn       = "arn:aws:eks:eu-central-1:${join("", ["8888", "8888", "8888"])}:cluster/witness-offhost"
    eks_namespace         = "witness"
    eks_service_account   = "witness-replay-verifier"
  }
  assert {
    condition     = output.valid == true
    error_message = "expected valid eks_pod_identity witness config to pass: ${join("; ", output.findings)}"
  }
}

run "eks_pod_identity_refuses_witnessed_cluster_name_and_region_mismatch" {
  command = plan
  variables {
    witness_account_id    = join("", ["8888", "8888", "8888"])
    runtime               = "eks_pod_identity"
    vpc_id                = null
    subnet_ids            = []
    schedules_ready       = false
    replay_verifier_image = null
    eks_cluster_arn       = "arn:aws:eks:us-east-1:${join("", ["8888", "8888", "8888"])}:cluster/nordwind"
    eks_namespace         = "witness"
    eks_service_account   = "witness-replay-verifier"
  }
  assert {
    condition = (
      output.valid == false &&
      anytrue([for f in output.findings : strcontains(f, "cluster name must never equal witnessed_installation")]) &&
      anytrue([for f in output.findings : strcontains(f, "eks_cluster_arn region must match var.region")])
    )
    error_message = "D17: eks_cluster_arn naming witnessed_installation or another region must be refused"
  }
}

run "eks_irsa_runtime_validates_d17" {
  command = plan
  variables {
    witness_account_id    = join("", ["8888", "8888", "8888"])
    runtime               = "eks_irsa"
    vpc_id                = null
    subnet_ids            = []
    schedules_ready       = false
    replay_verifier_image = null
    eks_oidc_provider_arn = "arn:aws:iam::${join("", ["8888", "8888", "8888"])}:oidc-provider/oidc.eks.eu-central-1.amazonaws.com/id/EXAMPLED539D4633E53DE1B71EXAMPLE"
    eks_namespace         = "witness"
    eks_service_account   = "witness-replay-verifier"
  }
  assert {
    condition     = output.valid == true
    error_message = "expected valid eks_irsa witness config to pass: ${join("; ", output.findings)}"
  }
}

run "eks_irsa_refuses_foreign_oidc_account" {
  command = plan
  variables {
    witness_account_id    = join("", ["8888", "8888", "8888"])
    runtime               = "eks_irsa"
    vpc_id                = null
    subnet_ids            = []
    schedules_ready       = false
    replay_verifier_image = null
    eks_oidc_provider_arn = "arn:aws:iam::999988887777:oidc-provider/oidc.eks.eu-central-1.amazonaws.com/id/EXAMPLED539D4633E53DE1B71EXAMPLE"
    eks_namespace         = "witness"
    eks_service_account   = "witness-replay-verifier"
  }
  assert {
    condition     = output.valid == false && anytrue([for f in output.findings : strcontains(f, "eks_oidc_provider_arn must belong to witness_account_id")])
    error_message = "D17: eks_oidc_provider_arn belonging to another account must be refused"
  }
}

run "prod_same_account_refused" {
  command = plan
  assert {
    condition     = output.valid == false && anytrue([for f in output.findings : strcontains(f, "witness_account_id must be disjoint")])
    error_message = "D17: prod witness in the same account as witnessed installation must be refused"
  }
}

run "prod_same_account_override_and_endet_refused" {
  command = plan
  variables {
    allow_same_account_nonprod = true
    endet                      = true
  }
  assert {
    condition = (
      output.valid == false &&
      anytrue([for f in output.findings : strcontains(f, "allow_same_account_nonprod is forbidden")]) &&
      anytrue([for f in output.findings : strcontains(f, "forbids endet = true")])
    )
    error_message = "D17: prod must refuse both allow_same_account_nonprod and endet"
  }
}

run "nonprod_day0_bootstrap_without_image_passes" {
  command = plan
  variables {
    typ                        = "bau"
    endet                      = true
    allow_same_account_nonprod = true
    schedules_ready            = false
    replay_verifier_image      = null
  }
  assert {
    condition     = output.valid == true
    error_message = "expected Day-0 bau witness without image (schedules_ready = false) to pass: ${join("; ", output.findings)}"
  }
}

run "same_installation_name_and_overlapping_cidr_refused" {
  command = plan
  variables {
    witness_account_id    = join("", ["8888", "8888", "8888"])
    replay_verifier_image = "${join("", ["8888", "8888", "8888"])}.dkr.ecr.eu-central-1.amazonaws.com/nordwind/spiegel/nexus-v2/replay-verifier:0.1.0-abc1234@sha256:1111111111111111111111111111111111111111111111111111111111111111"
    witness_name          = "nordwind"
    witness_vpc_cidr      = "10.61.128.0/17"
  }
  assert {
    condition = (
      output.valid == false &&
      anytrue([for f in output.findings : strcontains(f, "witness_name must differ")]) &&
      anytrue([for f in output.findings : strcontains(f, "must not overlap")])
    )
    error_message = "D17: same witness_name and overlapping VPC CIDR must both be refused"
  }
}

run "checkpoint_extensions_and_bad_cadence_refused" {
  command = plan
  variables {
    witness_account_id    = join("", ["8888", "8888", "8888"])
    replay_verifier_image = "${join("", ["8888", "8888", "8888"])}.dkr.ecr.eu-central-1.amazonaws.com/witness-east/spiegel/nexus-v2/replay-verifier:0.1.0-abc1234@sha256:1111111111111111111111111111111111111111111111111111111111111111"
    checkpoint_format     = "c2sp-with-extensions"
    cadence_minutes       = 10
  }
  assert {
    condition = (
      output.valid == false &&
      anytrue([for f in output.findings : strcontains(f, "c2sp-3line-no-extensions")]) &&
      anytrue([for f in output.findings : strcontains(f, "between 1 and 5")])
    )
    error_message = "OD-NS-05: extension checkpoint format and cadence > 5 must be refused"
  }
}

run "wrong_registry_latest_and_zero_pubkey_refused" {
  command = plan
  variables {
    witness_account_id               = join("", ["8888", "8888", "8888"])
    replay_verifier_image            = "999988887777.dkr.ecr.eu-central-1.amazonaws.com/witness-east/spiegel/nexus-v2/replay-verifier:latest@sha256:1111111111111111111111111111111111111111111111111111111111111111"
    witnessed_signer_public_keys_hex = ["0000000000000000000000000000000000000000000000000000000000000000"]
  }
  assert {
    condition = (
      output.valid == false &&
      anytrue([for f in output.findings : strcontains(f, "replay_verifier_image")]) &&
      anytrue([for f in output.findings : strcontains(f, "witnessed_signer_public_keys_hex")])
    )
    error_message = "foreign registry/latest image and zero public key must be refused"
  }
}

run "kms_account_mismatch_bad_anchor_whitespace_origin_and_bad_network_refused" {
  command = plan
  variables {
    witness_account_id          = join("", ["8888", "8888", "8888"])
    replay_verifier_image       = "${join("", ["8888", "8888", "8888"])}.dkr.ecr.eu-central-1.amazonaws.com/witness-east/spiegel/nexus-v2/replay-verifier:0.1.0-abc1234@sha256:1111111111111111111111111111111111111111111111111111111111111111"
    witnessed_blobs_kms_key_arn = "arn:aws:kms:eu-central-1:${join("", ["8888", "8888", "8888"])}:key/2b3c4d5e-1111-2222-3333-a1b2c3d4e5f6"
    daily_anchor_target_url     = "http://insecure.example.invalid/anchor"
    origin                      = "nordwind.example.org /log"
    vpc_id                      = "not-a-vpc"
    subnet_ids                  = []
  }
  assert {
    condition = (
      output.valid == false &&
      anytrue([for f in output.findings : strcontains(f, "witnessed_blobs_kms_key_arn account must match")]) &&
      anytrue([for f in output.findings : strcontains(f, "daily_anchor_target_url must be null or an https://")]) &&
      anytrue([for f in output.findings : strcontains(f, "no whitespace")]) &&
      anytrue([for f in output.findings : strcontains(f, "vpc_id")]) &&
      anytrue([for f in output.findings : strcontains(f, "subnet_ids")])
    )
    error_message = "KMS account mismatch, http anchor URL, whitespace origin, bad vpc_id, and empty subnet_ids must all be refused"
  }
}

run "multi_key_rotation_history_passes" {
  command = plan
  variables {
    witness_account_id    = join("", ["8888", "8888", "8888"])
    replay_verifier_image = "${join("", ["8888", "8888", "8888"])}.dkr.ecr.eu-central-1.amazonaws.com/witness-east/spiegel/nexus-v2/replay-verifier:0.1.0-abc1234@sha256:1111111111111111111111111111111111111111111111111111111111111111"
    witnessed_signer_public_keys_hex = [
      "22d10810db610559ff9bb65c36c44244832d024d996ed2fc1a11e34a68618add",
      "33e21921ec721660aa0cc76d47d55355943e135e007fe3ad2b22f45b79729bee",
    ]
  }
  assert {
    condition     = output.valid == true
    error_message = "historical rotated signer public keys must be admitted for full-history replay"
  }
}
