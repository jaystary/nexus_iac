# Offline OpenTofu unit tests for Store-2 Authority Store KMS/IAM/S3 policy builder (Issue #189, MF-8, OD-5).
# Zero providers; verifies strict least-privilege IAM (no kms:* or Resource: "*"), prefix disjointness, KMS key
# separation, non-WORM unversioned DEK bucket enforcement, and off-host witness isolation.

variables {
  installation         = "nordwind"
  factory              = "werk"
  account_id           = "999988887777"
  region               = "eu-central-1"
  typ                  = "prod"
  endet                = false
  blob_retention       = true
  blobs_bucket_arn     = "arn:aws:s3:::nordwind-999988887777-kern-blobs"
  deks_bucket_arn      = "arn:aws:s3:::nordwind-999988887777-kern-deks"
  kernel_role_arn      = "arn:aws:iam::999988887777:role/nordwind-kern-blobs"
  ebs_key_arn          = "arn:aws:kms:eu-central-1:999988887777:key/11111111-1111-1111-1111-a1b2c3d4e5f6"
  signer_kms_key_arn   = "arn:aws:kms:eu-central-1:999988887777:key/22222222-2222-2222-2222-b2c3d4e5f6a7"
  dek_kms_key_arn      = "arn:aws:kms:eu-central-1:999988887777:key/33333333-3333-3333-3333-c3d4e5f6a7b8"
  witness_role_arn     = null
  ledger_prefix        = "epoche/befugnis"
  identity_link_prefix = "identity-links"
  dek_prefix           = "subject-deks"
}

run "prod_permanent_valid_zero_wildcard_kms_and_strict_prefix_separation" {
  command = plan
  variables {
    witness_role_arn = "arn:aws:iam::${join("", ["8888", "8888", "8888"])}:role/witness-east-replay-verifier"
  }

  assert {
    condition     = output.valid == true && length(output.findings) == 0
    error_message = "expected valid prod Store-2 config: ${join("; ", output.findings)}"
  }

  assert {
    condition = (
      output.ledger_full_prefix == "epoche/befugnis/werk/"
      && output.identity_link_full_prefix == "identity-links/werk/"
      && output.dek_full_prefix == "subject-deks/werk/"
      && output.encryption_context_purpose == "store2-identity-link-dek"
    )
    error_message = "unexpected canonical Store-2 prefixes or purpose"
  }

  # Zero kms:* or wildcard kms:...* actions in either the KMS key policy or IAM statements.
  assert {
    condition = (
      !can(regex("kms:[^\"\\s]*\\*", output.dek_kms_key_policy_json))
      && !can(regex("kms:[^\"\\s]*\\*", jsonencode(output.kernel_store2_iam_statements)))
    )
    error_message = "wildcard KMS action found in Store-2 KMS or IAM policy"
  }

  # Zero Resource: "*" in IAM identity statements.
  assert {
    condition     = alltrue([for s in output.kernel_store2_iam_statements : alltrue([for r in s.Resource : r != "*"])])
    error_message = "wildcard Resource \"*\" forbidden in kernel_store2_iam_statements"
  }

  # IAM statements grant s3:DeleteObject strictly on kern_subject_deks/subject-deks/werk/* and explicitly deny on kern_blobs/*.
  assert {
    condition = (
      anytrue([
        for s in output.kernel_store2_iam_statements :
        s.Sid == "Store2SubjectDekObjectsShred"
        && s.Effect == "Allow"
        && s.Action == ["s3:DeleteObject"]
        && s.Resource == ["arn:aws:s3:::nordwind-999988887777-kern-deks/subject-deks/werk/*"]
      ])
      && anytrue([
        for s in output.kernel_store2_iam_statements :
        s.Sid == "Store2DenyKernelBlobDestruction"
        && s.Effect == "Deny"
        && contains(s.Action, "s3:DeleteObject")
        && s.Resource == ["arn:aws:s3:::nordwind-999988887777-kern-blobs/*"]
      ])
    )
    error_message = "DEK shred allow and WORM blob delete deny mismatch"
  }

  # KMS key policy separates admin from crypto, requires 4-key EncryptionContext + direct call, and denies grants/encrypt.
  assert {
    condition = (
      !contains(jsondecode(output.dek_kms_key_policy_json).Statement[0].Action, "kms:Decrypt")
      && !contains(jsondecode(output.dek_kms_key_policy_json).Statement[0].Action, "kms:GenerateDataKey")
      && contains(jsondecode(output.dek_kms_key_policy_json).Statement[0].Action, "kms:PutKeyPolicy")
      && contains(jsondecode(output.dek_kms_key_policy_json).Statement[0].Action, "kms:GetKeyPolicy")
      && length(jsondecode(output.dek_kms_key_policy_json).Statement) == 14
    )
    error_message = "unexpected KMS key policy admin/crypto separation"
  }

  # WORM blobs policy explicitly denies non-kernel GetObject* on identity-links/* and confines witness ListBucket strictly to public D17 prefixes.
  assert {
    condition = (
      anytrue([
        for s in output.blobs_bucket_store2_deny_statements :
        s.Sid == "DenyNonKernelReadIdentityLinks"
        && s.Effect == "Deny"
        && s.Action == ["s3:GetObject*"]
        && s.Resource == ["arn:aws:s3:::nordwind-999988887777-kern-blobs/identity-links/*"]
      ])
      && anytrue([
        for s in output.blobs_bucket_store2_deny_statements :
        s.Sid == "DenyWitnessListBlobsWithoutPrefix"
      ])
      && anytrue([
        for s in output.blobs_bucket_store2_deny_statements :
        s.Sid == "DenyWitnessListBlobsDisallowedPrefix"
        && s.Condition.StringNotLike["s3:prefix"] == ["tlog-tiles", "tlog-tiles/*", "checkpoints", "checkpoints/*", "epoche/befugnis", "epoche/befugnis/*"]
      ])
      && anytrue([
        for s in output.blobs_bucket_store2_deny_statements :
        s.Sid == "DenyStore2SseDowngrade"
        && s.Condition.Null["s3:x-amz-server-side-encryption"] == "false"
      ])
    )
    error_message = "WORM blobs bucket Store-2 deny statements missing identity-links isolation, witness prefix fence, or Null=false SSE guard"
  }

  # DEKs bucket policy blocks versioning/ObjectLock, enforces If-None-Match: *, denies GetObject* + prefix list + delete for non-kernel on permanent, and blocks witness.
  assert {
    condition = (
      anytrue([for s in jsondecode(output.deks_bucket_policy_json).Statement : s.Sid == "DenyEnablingVersioningOrObjectLock"])
      && anytrue([for s in jsondecode(output.deks_bucket_policy_json).Statement : s.Sid == "DenyNonKernelDekObjectAccess" && contains(s.Action, "s3:GetObject*")])
      && anytrue([for s in jsondecode(output.deks_bucket_policy_json).Statement : s.Sid == "DenyNonKernelDekListWithPrefix"])
      && anytrue([for s in jsondecode(output.deks_bucket_policy_json).Statement : s.Sid == "DenyNonKernelDekDelete"])
      && anytrue([for s in jsondecode(output.deks_bucket_policy_json).Statement : s.Sid == "DenyWitnessDekBucketAll"])
      && anytrue([for s in jsondecode(output.deks_bucket_policy_json).Statement : s.Sid == "DenyDekSseDowngrade" && s.Condition.Null["s3:x-amz-server-side-encryption"] == "false"])
    )
    error_message = "DEK bucket policy missing versioning/lock deny, GetObject* deny, prefix-list deny, permanent delete deny, Null=false SSE guard, or witness deny"
  }
}

run "bau_throwaway_allows_teardown_delete_while_restricting_kernel_to_factory_prefix" {
  command = plan
  variables {
    typ            = "bau"
    endet          = true
    blob_retention = false
  }

  assert {
    condition     = output.valid == true && length(output.findings) == 0
    error_message = "expected valid bau throwaway config: ${join("; ", output.findings)}"
  }

  assert {
    condition = (
      !anytrue([for s in jsondecode(output.deks_bucket_policy_json).Statement : s.Sid == "DenyNonKernelDekDelete"])
      && anytrue([for s in jsondecode(output.deks_bucket_policy_json).Statement : s.Sid == "DenyKernelDekDeleteOutsideFactoryPrefix"])
      && !anytrue([for s in jsondecode(output.deks_bucket_policy_json).Statement : s.Sid == "DenyWitnessDekBucketAll"])
    )
    error_message = "expected bau throwaway DEK bucket policy to keep kernel prefix-scoped while permitting teardown force_destroy"
  }
}

run "prod_without_blob_retention_refused" {
  command = plan
  variables {
    typ            = "prod"
    blob_retention = false
  }
  assert {
    condition     = output.valid == false && anytrue([for f in output.findings : strcontains(f, "blob_retention")])
    error_message = "expected prod without blob_retention to be refused"
  }
}

run "overlapping_ledger_and_identity_link_prefixes_refused" {
  command = plan
  variables {
    ledger_prefix        = "epoche/befugnis"
    identity_link_prefix = "epoche/befugnis/identity"
  }
  assert {
    condition     = output.valid == false && anytrue([for f in output.findings : strcontains(f, "prefix-disjoint")])
    error_message = "expected child identity_link_prefix under ledger_prefix to be refused"
  }
}

run "parent_identity_link_prefix_over_ledger_refused" {
  command = plan
  variables {
    ledger_prefix        = "identity-links/ledger"
    identity_link_prefix = "identity-links"
  }
  assert {
    condition     = output.valid == false && anytrue([for f in output.findings : strcontains(f, "prefix-disjoint")])
    error_message = "expected ledger_prefix nested inside identity_link_prefix to be refused"
  }
}

run "identical_ledger_and_identity_link_prefixes_refused" {
  command = plan
  variables {
    ledger_prefix        = "epoche/befugnis"
    identity_link_prefix = "epoche/befugnis"
  }
  assert {
    condition     = output.valid == false && anytrue([for f in output.findings : strcontains(f, "prefix-disjoint")])
    error_message = "expected identical Store-2 prefixes to be refused"
  }
}

run "reserved_tlog_tiles_prefix_refused" {
  command = plan
  variables {
    ledger_prefix = "tlog-tiles/authority"
  }
  assert {
    condition     = output.valid == false && anytrue([for f in output.findings : strcontains(f, "reserved kern_blobs root")])
    error_message = "expected tlog-tiles prefix collision to be refused"
  }
}

run "traversal_and_wildcard_prefix_refused" {
  command = plan
  variables {
    identity_link_prefix = "../identity-links"
    dek_prefix           = "subject-deks/*"
  }
  assert {
    condition     = output.valid == false && length(output.findings) >= 2
    error_message = "expected traversal and wildcard prefixes to be refused"
  }
}

run "reusing_ebs_key_for_dek_kms_refused" {
  command = plan
  variables {
    dek_kms_key_arn = "arn:aws:kms:eu-central-1:999988887777:key/11111111-1111-1111-1111-a1b2c3d4e5f6"
  }
  assert {
    condition     = output.valid == false && anytrue([for f in output.findings : strcontains(f, "distinct from ebs_key_arn")])
    error_message = "expected dek_kms_key_arn == ebs_key_arn to be refused"
  }
}

run "reusing_signer_key_for_dek_kms_refused" {
  command = plan
  variables {
    dek_kms_key_arn = "arn:aws:kms:eu-central-1:999988887777:key/22222222-2222-2222-2222-b2c3d4e5f6a7"
  }
  assert {
    condition     = output.valid == false && anytrue([for f in output.findings : strcontains(f, "distinct from signer_kms_key_arn")])
    error_message = "expected dek_kms_key_arn == signer_kms_key_arn to be refused"
  }
}

run "reusing_worm_blobs_bucket_for_deks_refused" {
  command = plan
  variables {
    deks_bucket_arn = "arn:aws:s3:::nordwind-999988887777-kern-blobs"
  }
  assert {
    condition     = output.valid == false && anytrue([for f in output.findings : strcontains(f, "distinct from blobs_bucket_arn")])
    error_message = "expected deks_bucket_arn == blobs_bucket_arn to be refused"
  }
}

run "witness_role_equal_kernel_role_refused" {
  command = plan
  variables {
    witness_role_arn = "arn:aws:iam::999988887777:role/nordwind-kern-blobs"
  }
  assert {
    condition     = output.valid == false && anytrue([for f in output.findings : strcontains(f, "distinct from kernel_role_arn")])
    error_message = "expected witness_role_arn == kernel_role_arn to be refused"
  }
}
