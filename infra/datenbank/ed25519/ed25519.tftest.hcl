# Offline cryptographic extraction guard for Ed25519 SPKI DER -> raw 32-byte lowercase hex (Issue #45).

run "orchard_ed25519_vector" {
  command = plan
  variables {
    public_key_b64 = "MCowBQYDK2VwAyEAItEIENthBVn/m7ZcNsRCRIMtAk2ZbtL8GhHjSmhhit0="
  }
  assert {
    condition     = output.valid && output.public_key_hex == "22d10810db610559ff9bb65c36c44244832d024d996ed2fc1a11e34a68618add"
    error_message = "Expected exact 32-byte Ed25519 hex for orchard vector."
  }
}

run "openssl_ed25519_vector" {
  command = plan
  variables {
    public_key_b64 = "MCowBQYDK2VwAyEA51218na1nuPY+qd1wyiJO1vLcvy0t6iqbL3xUp6pVPY="
  }
  assert {
    condition     = output.valid && output.public_key_hex == "e75db5f276b59ee3d8faa775c328893b5bcb72fcb4b7a8aa6cbdf1529ea954f6"
    error_message = "Expected exact 32-byte Ed25519 hex for OpenSSL-generated Ed25519 vector."
  }
}

run "edge_bytes_00_and_ff_with_whitespace" {
  command = plan
  variables {
    public_key_b64 = "MCowBQYDK2VwAyEA\nAP8B/gL9A/wE+wX6BvkH+Aj3CfYK9Qv0DPMN8g7xD/A=\n"
  }
  assert {
    condition     = output.valid && output.public_key_hex == "00ff01fe02fd03fc04fb05fa06f907f808f709f60af50bf40cf30df20ef10ff0"
    error_message = "Expected exact 32-byte hex across 0x00/0xff boundaries and line-wrapped base64."
  }
}

run "wrong_oid_p256_refused" {
  command = plan
  variables {
    public_key_b64 = "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAERNFi3ki5NSfVtqpY2QFiZm95fpyX8vWjnAWa6ZItYBfoG6cibDUGXoTNTuNjm7y/NRYPVpdOCrpG561VTYUGOw=="
  }
  assert {
    condition     = !output.valid && output.public_key_hex == null
    error_message = "Non-Ed25519 (P-256) SPKI DER must fail closed."
  }
}

run "truncated_der_refused" {
  command = plan
  variables {
    public_key_b64 = "MCowBQYDK2VwAyEAItEIENthBVn="
  }
  assert {
    condition     = !output.valid && output.public_key_hex == null
    error_message = "Truncated SPKI DER must fail closed."
  }
}

run "non_canonical_base64_padding_bits_refused" {
  command = plan
  variables {
    # Last data char changed from '0' (index 52, low 2 bits 00) to '1' (index 53, low 2 bits 01).
    public_key_b64 = "MCowBQYDK2VwAyEAItEIENthBVn/m7ZcNsRCRIMtAk2ZbtL8GhHjSmhhit1="
  }
  assert {
    condition     = !output.valid && output.public_key_hex == null
    error_message = "Non-canonical base64 padding bits must fail closed."
  }
}

run "all_zero_key_refused" {
  command = plan
  variables {
    public_key_b64 = "MCowBQYDK2VwAyEAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
  }
  assert {
    condition     = !output.valid && output.public_key_hex == null
    error_message = "All-zero Ed25519 public key must fail closed."
  }
}

run "empty_input_refused" {
  command = plan
  variables {
    public_key_b64 = ""
  }
  assert {
    condition     = !output.valid && output.public_key_hex == null
    error_message = "Empty input must fail closed."
  }
}

run "null_input_refused" {
  command = plan
  variables {
    public_key_b64 = null
  }
  assert {
    condition     = !output.valid && output.public_key_hex == null
    error_message = "Null input must fail closed."
  }
}
