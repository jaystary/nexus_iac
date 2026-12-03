#!/usr/bin/env python3
"""Offline policy-evaluation and simulated DEK-shredding separation proof for Store-2 Authority Store (Issue #189, MF-8, OD-5).

Evaluates the REAL JSON IAM, KMS key, and S3 bucket policies emitted by OpenTofu module `infra/datenbank/store2_policy`
using a strict AWS IAM/KMS/S3 policy evaluator (explicit Deny overrides Allow, exact EncryptionContext enforcement,
zero wildcard KMS actions, zero Resource: "*" in IAM identity policies), and runs an end-to-end cryptographic
simulation proving:

  1. Before shredding: kernel-node generates a per-subject DEK via KMS GenerateDataKey bound to the 4-key
     EncryptionContext (nexus:purpose, nexus:installation, nexus:factory, nexus:subject), writes the KMS-wrapped DEK
     into unversioned non-WORM kern_subject_deks (If-None-Match: *), encrypts IdentityLinkBlob (#294) client-side
     under that DEK into WORM kern_blobs/identity-links/<factory>/, and writes clear pseudonymous AccountLedger (#352)
     into WORM kern_blobs/epoche/befugnis/<factory>/.
  2. Off-host D17 witness reads and verifies AccountLedger under epoche/befugnis/<factory>/ while being explicitly
     DENIED reading or listing kern_blobs/identity-links/*, DENIED all access to kern_subject_deks, and DENIED
     kms:Decrypt / kms:GenerateDataKey on kern_identity_link_dek.
  3. GDPR Art. 17 crypto-shredding of subject-1 executes s3:DeleteObject on kern_subject_deks/subject-deks/<factory>/sub-1.dek
     (ALLOWED, unversioned permanent erasure) while s3:DeleteObject on WORM kern_blobs is EXPLICITLY DENIED.
  4. After shredding subject-1: subject-1's IdentityLinkBlob ciphertext in WORM kern_blobs contains zero PII and is
     permanently unrecoverable (DEK gone, wrong-subject DEK fails AEAD tag, wrong EncryptionContext denied by KMS),
     subject-2's IdentityLinkBlob remains decryptable (strict per-subject isolation), and AccountLedger remains
     byte-for-byte intact for D17 off-host replay verification.

Standard library only (runs identically on macOS and Linux CI runners with zero external crypto packages).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import pathlib
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
MODULE_DIR = HERE / "store2_policy"

ACCOUNT_ID = "999988887777"
WITNESS_ACCOUNT_ID = "".join(["8888", "8888", "8888"])
REGION = "eu-central-1"
INSTALLATION = "nordwind"
FACTORY = "werk"
BLOBS_BUCKET = f"{INSTALLATION}-{ACCOUNT_ID}-kern-blobs"
DEKS_BUCKET = f"{INSTALLATION}-{ACCOUNT_ID}-kern-deks"
BLOBS_BUCKET_ARN = f"arn:aws:s3:::{BLOBS_BUCKET}"
DEKS_BUCKET_ARN = f"arn:aws:s3:::{DEKS_BUCKET}"
KERNEL_ROLE_ARN = f"arn:aws:iam::{ACCOUNT_ID}:role/{INSTALLATION}-kern-blobs"
ADMIN_ROLE_ARN = f"arn:aws:iam::{ACCOUNT_ID}:role/fabrik-admin"
OTHER_ROLE_ARN = f"arn:aws:iam::{ACCOUNT_ID}:role/other-workload"
WITNESS_ROLE_ARN = f"arn:aws:iam::{WITNESS_ACCOUNT_ID}:role/witness-east-replay-verifier"
EBS_KEY_ARN = f"arn:aws:kms:{REGION}:{ACCOUNT_ID}:key/11111111-1111-1111-1111-a1b2c3d4e5f6"
SIGNER_KEY_ARN = f"arn:aws:kms:{REGION}:{ACCOUNT_ID}:key/22222222-2222-2222-2222-b2c3d4e5f6a7"
DEK_KEY_ARN = f"arn:aws:kms:{REGION}:{ACCOUNT_ID}:key/33333333-3333-3333-3333-c3d4e5f6a7b8"


def toolchain_tofu() -> str:
    tc = subprocess.check_output(
        [sys.executable, str(ROOT / "tools" / "toolchain" / "fetch.py"), "--dir"],
        text=True,
    ).strip()
    return str(pathlib.Path(tc) / "bin" / "tofu")


def _as_list(value):
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _glob_match(pattern: str, value: str, *, case_insensitive: bool = False) -> bool:
    if case_insensitive:
        pattern = pattern.lower()
        value = value.lower()
    # Translate AWS IAM wildcard syntax (* and ? only; literal [...] must not act as fnmatch char classes).
    regex = "^" + "".join(".*" if ch == "*" else "." if ch == "?" else re.escape(ch) for ch in pattern) + "$"
    return re.match(regex, value, flags=re.DOTALL) is not None


def _principal_matches(stmt_principal, principal_arn: str) -> bool:
    if stmt_principal is None:
        return True  # Identity-based policy statement
    if stmt_principal == "*":
        return True
    if isinstance(stmt_principal, dict):
        aws_principals = _as_list(stmt_principal.get("AWS"))
        for entry in aws_principals:
            if entry == "*":
                return True
            if entry == principal_arn:
                return True
            # arn:aws:iam::<acct>:root matches any principal in that account.
            m = re.fullmatch(r"arn:aws:iam::([0-9]{12}):root", entry)
            if m and re.match(rf"^arn:aws:iam::{m.group(1)}:", principal_arn):
                return True
    return False


def _action_matches(stmt_actions, action: str) -> bool:
    return any(_glob_match(pat, action, case_insensitive=True) for pat in _as_list(stmt_actions))


def _resource_matches(stmt: dict, resource: str) -> bool:
    if "Resource" in stmt:
        return any(_glob_match(pat, resource) for pat in _as_list(stmt["Resource"]))
    if "NotResource" in stmt:
        return not any(_glob_match(pat, resource) for pat in _as_list(stmt["NotResource"]))
    return False


NEGATED_OPS = frozenset({"StringNotEquals", "StringNotLike", "ArnNotEquals"})


def _condition_op_matches(op: str, key: str, expected_values, ctx: dict) -> bool:
    expected = _as_list(expected_values)
    present = key in ctx and ctx[key] is not None
    val = ctx.get(key)

    if op == "Null":
        want_null = str(expected[0]).lower() == "true"
        return (not present) == want_null

    if op.endswith("IfExists"):
        if not present:
            return True
        base_op = op[: -len("IfExists")]
    else:
        base_op = op
        if not present:
            # Per AWS IAM condition evaluation semantics, negated operators (StringNotEquals, StringNotLike,
            # ArnNotEquals) evaluate to true when the context key is absent, whereas positive operators evaluate false.
            return base_op in NEGATED_OPS

    sval = str(val).lower() if isinstance(val, bool) else str(val)

    if base_op == "Bool":
        return any(sval.lower() == str(e).lower() for e in expected)
    if base_op == "StringEquals":
        return any(sval == str(e) for e in expected)
    if base_op == "StringNotEquals":
        return all(sval != str(e) for e in expected)
    if base_op == "StringLike":
        return any(_glob_match(str(e), sval) for e in expected)
    if base_op == "StringNotLike":
        return all(not _glob_match(str(e), sval) for e in expected)
    if base_op == "ArnEquals":
        return any(sval == str(e) for e in expected)
    if base_op == "ArnNotEquals":
        return all(sval != str(e) for e in expected)
    raise AssertionError(f"unsupported IAM condition operator in test simulator: {op}")


def _conditions_match(conditions: dict, ctx: dict) -> bool:
    for op, kv in (conditions or {}).items():
        for key, expected in kv.items():
            if not _condition_op_matches(op, key, expected, ctx):
                return False
    return True


def evaluate_policy_statements(statements: list[dict], principal_arn: str, action: str, resource: str, ctx: dict) -> str:
    """Return 'explicit_deny', 'allow', or 'implicit_deny' per AWS IAM evaluation rules."""
    full_ctx = dict(ctx)
    full_ctx.setdefault("aws:PrincipalArn", principal_arn)
    allowed = False
    for stmt in statements:
        if not _principal_matches(stmt.get("Principal"), principal_arn):
            continue
        if not _action_matches(stmt.get("Action"), action):
            continue
        if not _resource_matches(stmt, resource):
            continue
        if not _conditions_match(stmt.get("Condition"), full_ctx):
            continue
        if stmt["Effect"] == "Deny":
            return "explicit_deny"
        if stmt["Effect"] == "Allow":
            allowed = True
    return "allow" if allowed else "implicit_deny"


def evaluate_kms_request(
    key_policy_stmts: list[dict],
    iam_policy_stmts: list[dict] | None,
    principal_arn: str,
    action: str,
    key_arn: str,
    ctx: dict,
) -> tuple[bool, str]:
    """Evaluate AWS KMS key policy + caller IAM policy (both must allow for non-root IAM principals; any Deny wins)."""
    # AWS KMS key policies use Resource = "*" to represent the key itself.
    kp_res = evaluate_policy_statements(key_policy_stmts, principal_arn, action, "*", ctx)
    if kp_res == "explicit_deny":
        return False, "kms_key_policy:explicit_deny"
    iam_res = "allow" if iam_policy_stmts is None else evaluate_policy_statements(iam_policy_stmts, principal_arn, action, key_arn, ctx)
    if iam_res == "explicit_deny":
        return False, "iam_policy:explicit_deny"
    if kp_res == "allow" and iam_res == "allow":
        return True, "allow"
    return False, f"implicit_deny(kp={kp_res},iam={iam_res})"


def evaluate_s3_request(
    bucket_policy_stmts: list[dict],
    iam_policy_stmts: list[dict] | None,
    principal_arn: str,
    action: str,
    resource: str,
    ctx: dict,
    *,
    cross_account: bool = False,
) -> tuple[bool, str]:
    """Evaluate AWS S3 bucket policy + caller IAM policy."""
    bp_res = evaluate_policy_statements(bucket_policy_stmts, principal_arn, action, resource, ctx)
    if bp_res == "explicit_deny":
        return False, "bucket_policy:explicit_deny"
    iam_res = "allow" if iam_policy_stmts is None else evaluate_policy_statements(iam_policy_stmts, principal_arn, action, resource, ctx)
    if iam_res == "explicit_deny":
        return False, "iam_policy:explicit_deny"
    if cross_account:
        # Cross-account S3 access requires BOTH bucket policy Allow and caller IAM Allow.
        if bp_res == "allow" and iam_res == "allow":
            return True, "allow"
        return False, f"cross_account_implicit_deny(bp={bp_res},iam={iam_res})"
    # Same-account S3 access succeeds if either bucket or IAM allows and neither explicitly denies.
    if bp_res == "allow" or iam_res == "allow":
        return True, "allow"
    return False, f"implicit_deny(bp={bp_res},iam={iam_res})"


# --- Stdlib Encrypt-then-MAC AEAD (HKDF-SHA256 + SHA-256 CTR + HMAC-SHA256 over AAD || nonce || ct) ---


def _kdf_subkeys(key: bytes, nonce: bytes) -> tuple[bytes, bytes]:
    enc_key = hmac.new(key, b"enc|" + nonce, hashlib.sha256).digest()
    mac_key = hmac.new(key, b"mac|" + nonce, hashlib.sha256).digest()
    return enc_key, mac_key


def _ctr_xor(enc_key: bytes, nonce: bytes, data: bytes) -> bytes:
    out = bytearray(len(data))
    counter = 0
    pos = 0
    while pos < len(data):
        block = hashlib.sha256(enc_key + nonce + counter.to_bytes(8, "big")).digest()
        take = min(len(block), len(data) - pos)
        for i in range(take):
            out[pos + i] = data[pos + i] ^ block[i]
        pos += take
        counter += 1
    return bytes(out)


def aead_seal(key: bytes, plaintext: bytes, aad: bytes) -> dict:
    assert len(key) == 32
    nonce = secrets.token_bytes(16)
    enc_key, mac_key = _kdf_subkeys(key, nonce)
    ct = _ctr_xor(enc_key, nonce, plaintext)
    tag = hmac.new(mac_key, aad + b"|" + nonce + b"|" + ct, hashlib.sha256).digest()
    return {"nonce": nonce.hex(), "ct": ct.hex(), "tag": tag.hex()}


def aead_open(key: bytes, envelope: dict, aad: bytes) -> bytes:
    nonce = bytes.fromhex(envelope["nonce"])
    ct = bytes.fromhex(envelope["ct"])
    tag = bytes.fromhex(envelope["tag"])
    enc_key, mac_key = _kdf_subkeys(key, nonce)
    expected = hmac.new(mac_key, aad + b"|" + nonce + b"|" + ct, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        raise ValueError("AEAD authentication tag mismatch (wrong DEK, tampered ciphertext, or AAD mismatch)")
    return _ctr_xor(enc_key, nonce, ct)


class AccessDeniedError(PermissionError):
    pass


class PreconditionFailedError(RuntimeError):
    pass


class NoSuchKeyError(KeyError):
    pass


class SimulatedKmsDekService:
    """Simulates AWS KMS GenerateDataKey/Decrypt governed by real OpenTofu dek_kms_key_policy_json + IAM policy."""

    def __init__(self, key_arn: str, key_policy_stmts: list[dict], iam_by_role: dict[str, list[dict] | None]):
        self.key_arn = key_arn
        self.key_policy_stmts = key_policy_stmts
        self.iam_by_role = iam_by_role
        self._kek = secrets.token_bytes(32)

    def _ctx(self, enc_ctx: dict, via_service: str | None = None) -> dict:
        ctx = {f"kms:EncryptionContext:{k}": v for k, v in enc_ctx.items()}
        if via_service is not None:
            ctx["kms:ViaService"] = via_service
        return ctx

    def _aad(self, enc_ctx: dict) -> bytes:
        return json.dumps(enc_ctx, sort_keys=True, separators=(",", ":")).encode("utf-8")

    def generate_data_key(self, principal_arn: str, enc_ctx: dict, via_service: str | None = None) -> tuple[bytes, bytes]:
        ok, why = evaluate_kms_request(
            self.key_policy_stmts,
            self.iam_by_role.get(principal_arn),
            principal_arn,
            "kms:GenerateDataKey",
            self.key_arn,
            self._ctx(enc_ctx, via_service),
        )
        if not ok:
            raise AccessDeniedError(f"kms:GenerateDataKey denied for {principal_arn}: {why}")
        plaintext_dek = secrets.token_bytes(32)
        wrapped = json.dumps(aead_seal(self._kek, plaintext_dek, self._aad(enc_ctx))).encode("utf-8")
        return plaintext_dek, wrapped

    def decrypt(self, principal_arn: str, ciphertext_blob: bytes, enc_ctx: dict, via_service: str | None = None) -> bytes:
        ok, why = evaluate_kms_request(
            self.key_policy_stmts,
            self.iam_by_role.get(principal_arn),
            principal_arn,
            "kms:Decrypt",
            self.key_arn,
            self._ctx(enc_ctx, via_service),
        )
        if not ok:
            raise AccessDeniedError(f"kms:Decrypt denied for {principal_arn}: {why}")
        return aead_open(self._kek, json.loads(ciphertext_blob.decode("utf-8")), self._aad(enc_ctx))


class SimulatedS3Bucket:
    """Simulates S3 bucket operations governed by real OpenTofu bucket policy + caller IAM policy."""

    def __init__(
        self,
        bucket_arn: str,
        bucket_policy_stmts: list[dict],
        iam_by_role: dict[str, list[dict] | None],
        *,
        worm_locked: bool,
    ):
        self.bucket_arn = bucket_arn
        self.bucket_policy_stmts = bucket_policy_stmts
        self.iam_by_role = iam_by_role
        self.worm_locked = worm_locked
        self.objects: dict[str, bytes] = {}

    def _is_cross_account(self, principal_arn: str) -> bool:
        return not principal_arn.startswith(f"arn:aws:iam::{ACCOUNT_ID}:")

    def _check(self, principal_arn: str, action: str, resource: str, ctx: dict):
        ok, why = evaluate_s3_request(
            self.bucket_policy_stmts,
            self.iam_by_role.get(principal_arn),
            principal_arn,
            action,
            resource,
            ctx,
            cross_account=self._is_cross_account(principal_arn),
        )
        if not ok:
            raise AccessDeniedError(f"{action} on {resource} denied for {principal_arn}: {why}")

    def put_object(
        self,
        principal_arn: str,
        key: str,
        body: bytes,
        *,
        if_none_match: str | None = "*",
        sse: str | None = None,
        kms_key_id: str | None = None,
        secure_transport: bool = True,
    ):
        ctx = {
            "aws:SecureTransport": secure_transport,
            "s3:ResourceAccount": ACCOUNT_ID,
            "s3:if-none-match": if_none_match,
            "s3:x-amz-server-side-encryption": sse,
            "s3:x-amz-server-side-encryption-aws-kms-key-id": kms_key_id,
        }
        self._check(principal_arn, "s3:PutObject", f"{self.bucket_arn}/{key}", ctx)
        if if_none_match == "*" and key in self.objects:
            raise PreconditionFailedError(f"412 Precondition Failed: {key} already exists")
        self.objects[key] = body

    def get_object(self, principal_arn: str, key: str, *, secure_transport: bool = True) -> bytes:
        ctx = {"aws:SecureTransport": secure_transport, "s3:ResourceAccount": ACCOUNT_ID}
        self._check(principal_arn, "s3:GetObject", f"{self.bucket_arn}/{key}", ctx)
        if key not in self.objects:
            raise NoSuchKeyError(key)
        return self.objects[key]

    def list_objects(self, principal_arn: str, prefix: str | None = None, *, secure_transport: bool = True) -> list[str]:
        ctx = {"aws:SecureTransport": secure_transport, "s3:ResourceAccount": ACCOUNT_ID, "s3:prefix": prefix}
        self._check(principal_arn, "s3:ListBucket", self.bucket_arn, ctx)
        if not prefix:
            return sorted(self.objects.keys())
        return sorted(k for k in self.objects if k.startswith(prefix))

    def delete_object(self, principal_arn: str, key: str, *, secure_transport: bool = True):
        ctx = {"aws:SecureTransport": secure_transport, "s3:ResourceAccount": ACCOUNT_ID}
        self._check(principal_arn, "s3:DeleteObject", f"{self.bucket_arn}/{key}", ctx)
        if self.worm_locked:
            raise AccessDeniedError(f"WORM Object Lock prevents deletion of {key}")
        self.objects.pop(key, None)


class Store2PolicyAndShreddingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = pathlib.Path(tempfile.mkdtemp(prefix="store2-shred-"))
        work = cls.tmp / "eval"
        shutil.copytree(MODULE_DIR, work)
        # Remove test files so tofu apply evaluates main.tf outputs cleanly.
        for f in work.glob("*.tftest.hcl"):
            f.unlink()
        (work / "terraform.tfvars.json").write_text(
            json.dumps(
                {
                    "installation": INSTALLATION,
                    "factory": FACTORY,
                    "account_id": ACCOUNT_ID,
                    "region": REGION,
                    "typ": "prod",
                    "endet": False,
                    "blob_retention": True,
                    "blobs_bucket_arn": BLOBS_BUCKET_ARN,
                    "deks_bucket_arn": DEKS_BUCKET_ARN,
                    "kernel_role_arn": KERNEL_ROLE_ARN,
                    "ebs_key_arn": EBS_KEY_ARN,
                    "signer_kms_key_arn": SIGNER_KEY_ARN,
                    "dek_kms_key_arn": DEK_KEY_ARN,
                    "witness_role_arn": WITNESS_ROLE_ARN,
                }
            ),
            encoding="utf-8",
        )
        tofu = toolchain_tofu()
        env = os.environ.copy()
        env["TF_DATA_DIR"] = str(cls.tmp / "tf-data")
        subprocess.run([tofu, f"-chdir={work}", "init", "-input=false", "-no-color"], check=True, env=env, capture_output=True)
        subprocess.run([tofu, f"-chdir={work}", "apply", "-auto-approve", "-input=false", "-no-color"], check=True, env=env, capture_output=True)
        raw = subprocess.check_output([tofu, f"-chdir={work}", "output", "-json"], env=env, text=True)
        cls.outputs = {k: v["value"] for k, v in json.loads(raw).items()}

        cls.dek_key_policy = json.loads(cls.outputs["dek_kms_key_policy_json"])["Statement"]
        cls.deks_bucket_policy = json.loads(cls.outputs["deks_bucket_policy_json"])["Statement"]
        cls.store2_iam_stmts = cls.outputs["kernel_store2_iam_statements"]
        cls.blobs_store2_denies = cls.outputs["blobs_bucket_store2_deny_statements"]

        # Compose full aws_iam_policy.kern_blobs (base statements from infra/datenbank/main.tf + emitted store2 statements).
        cls.kernel_full_iam = [
            {"Sid": "BlobBucketListForNotFound", "Effect": "Allow", "Action": ["s3:ListBucket"], "Resource": [BLOBS_BUCKET_ARN]},
            {"Sid": "BlobObjectsRead", "Effect": "Allow", "Action": ["s3:GetObject"], "Resource": [f"{BLOBS_BUCKET_ARN}/*"]},
            {
                "Sid": "BlobObjectsWriteOnce",
                "Effect": "Allow",
                "Action": ["s3:PutObject"],
                "Resource": [f"{BLOBS_BUCKET_ARN}/*"],
                "Condition": {"StringEquals": {"s3:if-none-match": "*"}},
            },
            {
                "Sid": "BlobKmsKeyViaS3",
                "Effect": "Allow",
                "Action": ["kms:Decrypt", "kms:GenerateDataKey", "kms:DescribeKey"],
                "Resource": [EBS_KEY_ARN],
                "Condition": {"StringEquals": {"kms:ViaService": f"s3.{REGION}.amazonaws.com"}},
            },
            {
                "Sid": "KernelSignerKmsSign",
                "Effect": "Allow",
                "Action": ["kms:Sign"],
                "Resource": [SIGNER_KEY_ARN],
                "Condition": {"StringEquals": {"kms:SigningAlgorithm": "ED25519_SHA_512"}},
            },
            *cls.store2_iam_stmts,
        ]

        # Compose full aws_s3_bucket_policy.kern_blobs (base WORM + witness read-only + emitted store2 denies).
        cls.blobs_full_bucket_policy = [
            {
                "Sid": "DenyInsecureTransport",
                "Effect": "Deny",
                "Principal": "*",
                "Action": "s3:*",
                "Resource": [BLOBS_BUCKET_ARN, f"{BLOBS_BUCKET_ARN}/*"],
                "Condition": {"Bool": {"aws:SecureTransport": "false"}},
            },
            {
                "Sid": "DenyPutObjectWithoutIfNoneMatch",
                "Effect": "Deny",
                "Principal": "*",
                "Action": "s3:PutObject",
                "Resource": f"{BLOBS_BUCKET_ARN}/*",
                "Condition": {"Null": {"s3:if-none-match": "true"}},
            },
            {
                "Sid": "DenyPutObjectNonStarIfNoneMatch",
                "Effect": "Deny",
                "Principal": "*",
                "Action": "s3:PutObject",
                "Resource": f"{BLOBS_BUCKET_ARN}/*",
                "Condition": {"StringNotEquals": {"s3:if-none-match": "*"}},
            },
            {
                "Sid": "DenyBlobDestruction",
                "Effect": "Deny",
                "Principal": "*",
                "Action": [
                    "s3:DeleteObject",
                    "s3:DeleteObjectVersion",
                    "s3:BypassGovernanceRetention",
                    "s3:PutObjectRetention",
                    "s3:PutObjectLegalHold",
                ],
                "Resource": f"{BLOBS_BUCKET_ARN}/*",
            },
            {
                "Sid": "AllowOffHostWitnessListBlobs",
                "Effect": "Allow",
                "Principal": {"AWS": WITNESS_ROLE_ARN},
                "Action": ["s3:ListBucket"],
                "Resource": BLOBS_BUCKET_ARN,
                "Condition": {"Bool": {"aws:SecureTransport": "true"}},
            },
            {
                "Sid": "AllowOffHostWitnessGetBlobs",
                "Effect": "Allow",
                "Principal": {"AWS": WITNESS_ROLE_ARN},
                "Action": ["s3:GetObject"],
                "Resource": f"{BLOBS_BUCKET_ARN}/*",
                "Condition": {"Bool": {"aws:SecureTransport": "true"}},
            },
            *cls.blobs_store2_denies,
        ]

        # Witness caller-side IAM policy (read-only on witnessed kern_blobs; zero access to kern_subject_deks or DEK KMS).
        cls.witness_iam = [
            {"Sid": "WitnessListBlobs", "Effect": "Allow", "Action": ["s3:ListBucket"], "Resource": [BLOBS_BUCKET_ARN]},
            {"Sid": "WitnessGetBlobs", "Effect": "Allow", "Action": ["s3:GetObject"], "Resource": [f"{BLOBS_BUCKET_ARN}/*"]},
        ]

        # Broad admin IAM policy (simulating an operator role in the same account to prove key/bucket policies still block data access).
        cls.admin_iam = [
            {"Sid": "AdminAll", "Effect": "Allow", "Action": ["s3:*", "kms:*"], "Resource": ["*"]},
        ]

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_zero_wildcard_kms_and_zero_wildcard_iam_resources(self):
        self.assertTrue(self.outputs["valid"], self.outputs["findings"])
        for stmt in self.dek_key_policy:
            for act in _as_list(stmt["Action"]):
                self.assertNotIn("*", act, f"wildcard KMS action forbidden in dek_kms_key_policy: {stmt['Sid']} -> {act}")
        for stmt in self.store2_iam_stmts:
            for act in _as_list(stmt["Action"]):
                self.assertNotIn("*", act, f"wildcard action forbidden in kernel_store2_iam_statements: {stmt['Sid']} -> {act}")
            for res in _as_list(stmt.get("Resource")):
                self.assertNotEqual(res, "*", f"Resource '*' forbidden in kernel_store2_iam_statements: {stmt['Sid']}")

    def test_kms_least_privilege_and_mandatory_4_key_encryption_context(self):
        valid_ctx = {
            "kms:EncryptionContext:nexus:purpose": "store2-identity-link-dek",
            "kms:EncryptionContext:nexus:installation": INSTALLATION,
            "kms:EncryptionContext:nexus:factory": FACTORY,
            "kms:EncryptionContext:nexus:subject": "sub-0001",
        }
        # Kernel node allowed for GenerateDataKey and Decrypt with full 4-key direct context.
        for act in ("kms:GenerateDataKey", "kms:Decrypt"):
            ok, why = evaluate_kms_request(self.dek_key_policy, self.kernel_full_iam, KERNEL_ROLE_ARN, act, DEK_KEY_ARN, valid_ctx)
            self.assertTrue(ok, f"expected {act} allowed for kernel-node: {why}")

        # Negative EncryptionContext and ViaService cases MUST all be explicitly denied.
        bad_contexts = [
            ("missing subject", {k: v for k, v in valid_ctx.items() if not k.endswith(":subject")}),
            ("empty subject", {**valid_ctx, "kms:EncryptionContext:nexus:subject": ""}),
            ("missing purpose", {k: v for k, v in valid_ctx.items() if not k.endswith(":purpose")}),
            ("wrong purpose", {**valid_ctx, "kms:EncryptionContext:nexus:purpose": "other-purpose"}),
            ("missing installation", {k: v for k, v in valid_ctx.items() if not k.endswith(":installation")}),
            ("wrong installation", {**valid_ctx, "kms:EncryptionContext:nexus:installation": "harbor"}),
            ("missing factory", {k: v for k, v in valid_ctx.items() if not k.endswith(":factory")}),
            ("wrong factory", {**valid_ctx, "kms:EncryptionContext:nexus:factory": "other-factory"}),
            ("via S3 service", {**valid_ctx, "kms:ViaService": f"s3.{REGION}.amazonaws.com"}),
        ]
        for label, bad_ctx in bad_contexts:
            for act in ("kms:GenerateDataKey", "kms:Decrypt"):
                with self.subTest(case=label, action=act):
                    ok, why = evaluate_kms_request(self.dek_key_policy, self.kernel_full_iam, KERNEL_ROLE_ARN, act, DEK_KEY_ARN, bad_ctx)
                    self.assertFalse(ok, f"expected {act} denied for {label}")
                    self.assertEqual(why, "kms_key_policy:explicit_deny", f"expected explicit key-policy deny for {label}, got {why}")

        # Disallowed crypto actions & CreateGrant are explicitly denied even for kernel-node and admin.
        for principal, iam in ((KERNEL_ROLE_ARN, self.kernel_full_iam), (ADMIN_ROLE_ARN, self.admin_iam)):
            for act in ("kms:Encrypt", "kms:ReEncryptFrom", "kms:ReEncryptTo", "kms:GenerateDataKeyWithoutPlaintext", "kms:CreateGrant"):
                ok, why = evaluate_kms_request(self.dek_key_policy, iam, principal, act, DEK_KEY_ARN, valid_ctx)
                self.assertFalse(ok, f"expected {act} denied for {principal}")
                self.assertEqual(why, "kms_key_policy:explicit_deny")

        # Admin role CAN manage the key (PutKeyPolicy/DescribeKey/EnableKeyRotation) without kms:* and CANNOT unwrap DEKs!
        for admin_act in ("kms:PutKeyPolicy", "kms:GetKeyPolicy", "kms:DescribeKey", "kms:EnableKeyRotation"):
            ok, why = evaluate_kms_request(self.dek_key_policy, self.admin_iam, ADMIN_ROLE_ARN, admin_act, DEK_KEY_ARN, {})
            self.assertTrue(ok, f"expected admin {admin_act} allowed: {why}")
        for crypto_act in ("kms:GenerateDataKey", "kms:Decrypt"):
            for non_kernel, iam in ((ADMIN_ROLE_ARN, self.admin_iam), (OTHER_ROLE_ARN, self.admin_iam), (WITNESS_ROLE_ARN, self.witness_iam)):
                ok, why = evaluate_kms_request(self.dek_key_policy, iam, non_kernel, crypto_act, DEK_KEY_ARN, valid_ctx)
                self.assertFalse(ok, f"expected {crypto_act} denied for {non_kernel}")
                self.assertEqual(why, "kms_key_policy:explicit_deny")

    def test_s3_bucket_policy_guards_and_opentofu_headbucket_compatibility(self):
        # OpenTofu admin HeadBucket (s3:ListBucket with no s3:prefix) MUST NOT be blocked on kern_subject_deks or kern_blobs!
        for bp, arn in ((self.deks_bucket_policy, DEKS_BUCKET_ARN), (self.blobs_full_bucket_policy, BLOBS_BUCKET_ARN)):
            ok, why = evaluate_s3_request(bp, self.admin_iam, ADMIN_ROLE_ARN, "s3:ListBucket", arn, {"aws:SecureTransport": True})
            self.assertTrue(ok, f"OpenTofu admin HeadBucket must succeed on {arn}: {why}")

        # Admin cannot enable versioning or Object Lock on kern_subject_deks!
        for lock_act in ("s3:PutBucketVersioning", "s3:PutBucketObjectLockConfiguration", "s3:PutObjectRetention", "s3:PutObjectLegalHold"):
            target = DEKS_BUCKET_ARN if "Bucket" in lock_act else f"{DEKS_BUCKET_ARN}/subject-deks/{FACTORY}/sub-1.dek"
            ok, why = evaluate_s3_request(self.deks_bucket_policy, self.admin_iam, ADMIN_ROLE_ARN, lock_act, target, {"aws:SecureTransport": True})
            self.assertFalse(ok, f"expected {lock_act} explicitly denied on kern_subject_deks")
            self.assertEqual(why, "bucket_policy:explicit_deny")

        # Admin cannot read (including GetObjectVersion/versionId=null copy bypass), write, list with ANY prefix
        # (including "" or short prefix "s"), or delete DEKs on permanent installation!
        dek_obj = f"{DEKS_BUCKET_ARN}/subject-deks/{FACTORY}/sub-1.dek"
        for act, res, ctx in (
            ("s3:GetObject", dek_obj, {"aws:SecureTransport": True}),
            ("s3:GetObjectVersion", dek_obj, {"aws:SecureTransport": True}),
            ("s3:PutObject", dek_obj, {"aws:SecureTransport": True, "s3:if-none-match": "*"}),
            ("s3:DeleteObject", dek_obj, {"aws:SecureTransport": True}),
            ("s3:ListBucket", DEKS_BUCKET_ARN, {"aws:SecureTransport": True, "s3:prefix": ""}),
            ("s3:ListBucket", DEKS_BUCKET_ARN, {"aws:SecureTransport": True, "s3:prefix": "s"}),
            ("s3:ListBucket", DEKS_BUCKET_ARN, {"aws:SecureTransport": True, "s3:prefix": "subject-deks/werk/"}),
        ):
            with self.subTest(admin_dek_deny=(act, ctx.get("s3:prefix"))):
                ok, why = evaluate_s3_request(self.deks_bucket_policy, self.admin_iam, ADMIN_ROLE_ARN, act, res, ctx)
                self.assertFalse(ok, f"expected admin {act} denied on kern_subject_deks")
                self.assertEqual(why, "bucket_policy:explicit_deny")

        # Kernel has unconditioned s3:ListBucket on kern_subject_deks so GetObject on a shredded DEK returns 404 (not 403).
        ok, why = evaluate_s3_request(
            self.deks_bucket_policy,
            self.kernel_full_iam,
            KERNEL_ROLE_ARN,
            "s3:ListBucket",
            DEKS_BUCKET_ARN,
            {"aws:SecureTransport": True, "s3:ResourceAccount": ACCOUNT_ID},
        )
        self.assertTrue(ok, f"expected unconditioned ListBucket allowed for kernel-node on kern_subject_deks: {why}")

        # Kernel PutObject with omitted SSE headers (bucket default SSE-KMS) OR explicit aws:kms+ebs_key_arn BOTH succeed!
        for label, sse_ctx in (
            ("omitted SSE headers", {"aws:SecureTransport": True, "s3:if-none-match": "*", "s3:ResourceAccount": ACCOUNT_ID}),
            (
                "explicit aws:kms + ebs_key_arn",
                {
                    "aws:SecureTransport": True,
                    "s3:if-none-match": "*",
                    "s3:ResourceAccount": ACCOUNT_ID,
                    "s3:x-amz-server-side-encryption": "aws:kms",
                    "s3:x-amz-server-side-encryption-aws-kms-key-id": EBS_KEY_ARN,
                },
            ),
        ):
            for bp, target in (
                (self.deks_bucket_policy, dek_obj),
                (self.blobs_full_bucket_policy, f"{BLOBS_BUCKET_ARN}/epoche/befugnis/{FACTORY}/epoch-1.json"),
                (self.blobs_full_bucket_policy, f"{BLOBS_BUCKET_ARN}/identity-links/{FACTORY}/blob-1.enc"),
            ):
                with self.subTest(sse_ok=(label, target)):
                    ok, why = evaluate_s3_request(bp, self.kernel_full_iam, KERNEL_ROLE_ARN, "s3:PutObject", target, sse_ctx)
                    self.assertTrue(ok, f"expected {label} allowed on {target}: {why}")

        # Witness ListBucket on kern_blobs: allowed ONLY on public D17 prefixes (tlog-tiles, checkpoints, epoche/befugnis);
        # DENIED on absent prefix, empty prefix "", prefix-shaving "i", and identity-links/*, plus GetObjectVersion!
        for pub_prefix in ("tlog-tiles/0", "checkpoints/latest", f"epoche/befugnis/{FACTORY}/"):
            ok, why = evaluate_s3_request(
                self.blobs_full_bucket_policy,
                self.witness_iam,
                WITNESS_ROLE_ARN,
                "s3:ListBucket",
                BLOBS_BUCKET_ARN,
                {"aws:SecureTransport": True, "s3:prefix": pub_prefix},
                cross_account=True,
            )
            self.assertTrue(ok, f"expected witness ListBucket allowed on public prefix {pub_prefix}: {why}")

        for bad_prefix in (None, "", "i", "id", "identity-links", f"identity-links/{FACTORY}/"):
            with self.subTest(witness_bad_prefix=bad_prefix):
                ctx = {"aws:SecureTransport": True}
                if bad_prefix is not None:
                    ctx["s3:prefix"] = bad_prefix
                ok, why = evaluate_s3_request(
                    self.blobs_full_bucket_policy,
                    self.witness_iam,
                    WITNESS_ROLE_ARN,
                    "s3:ListBucket",
                    BLOBS_BUCKET_ARN,
                    ctx,
                    cross_account=True,
                )
                self.assertFalse(ok, f"expected witness ListBucket denied on prefix {bad_prefix!r}")
                self.assertEqual(why, "bucket_policy:explicit_deny")

        ok, why = evaluate_s3_request(
            self.blobs_full_bucket_policy,
            self.witness_iam,
            WITNESS_ROLE_ARN,
            "s3:GetObjectVersion",
            f"{BLOBS_BUCKET_ARN}/identity-links/{FACTORY}/blob-1.enc",
            {"aws:SecureTransport": True},
            cross_account=True,
        )
        self.assertFalse(ok, "expected witness GetObjectVersion denied on identity-links/*")
        self.assertEqual(why, "bucket_policy:explicit_deny")

        # Kernel cannot write/read/delete DEKs outside subject-deks/<factory>/ or downgrade SSE or use DEK KMS key for S3 SSE!
        for label, act, res, ctx in (
            ("other factory put", "s3:PutObject", f"{DEKS_BUCKET_ARN}/subject-deks/other/sub-1.dek", {"aws:SecureTransport": True, "s3:if-none-match": "*", "s3:ResourceAccount": ACCOUNT_ID}),
            ("other factory delete", "s3:DeleteObject", f"{DEKS_BUCKET_ARN}/subject-deks/other/sub-1.dek", {"aws:SecureTransport": True, "s3:ResourceAccount": ACCOUNT_ID}),
            ("no if-none-match", "s3:PutObject", dek_obj, {"aws:SecureTransport": True, "s3:ResourceAccount": ACCOUNT_ID}),
            ("AES256 downgrade", "s3:PutObject", dek_obj, {"aws:SecureTransport": True, "s3:if-none-match": "*", "s3:x-amz-server-side-encryption": "AES256", "s3:ResourceAccount": ACCOUNT_ID}),
            ("wrong KMS key (DEK KEK for S3 SSE)", "s3:PutObject", dek_obj, {"aws:SecureTransport": True, "s3:if-none-match": "*", "s3:x-amz-server-side-encryption": "aws:kms", "s3:x-amz-server-side-encryption-aws-kms-key-id": DEK_KEY_ARN, "s3:ResourceAccount": ACCOUNT_ID}),
        ):
            with self.subTest(label):
                ok, why = evaluate_s3_request(self.deks_bucket_policy, self.kernel_full_iam, KERNEL_ROLE_ARN, act, res, ctx)
                self.assertFalse(ok, f"expected {label} denied, got {why}")

        # Kernel SSE-KMS ViaService on kern_subject_deks allows exact kms:GenerateDataKey/Decrypt on ebs_key_arn with bucket ARN.
        for act in ("kms:GenerateDataKey", "kms:Decrypt"):
            res = evaluate_policy_statements(
                self.kernel_full_iam,
                KERNEL_ROLE_ARN,
                act,
                EBS_KEY_ARN,
                {"kms:ViaService": f"s3.{REGION}.amazonaws.com", "kms:EncryptionContext:aws:s3:arn": DEKS_BUCKET_ARN},
            )
            self.assertEqual(res, "allow")

    def test_simulated_dek_shredding_renders_identity_link_unrecoverable_while_account_ledger_survives_d17_replay(self):
        iam_map = {
            KERNEL_ROLE_ARN: self.kernel_full_iam,
            WITNESS_ROLE_ARN: self.witness_iam,
            ADMIN_ROLE_ARN: self.admin_iam,
        }
        kms = SimulatedKmsDekService(DEK_KEY_ARN, self.dek_key_policy, iam_map)
        blobs = SimulatedS3Bucket(BLOBS_BUCKET_ARN, self.blobs_full_bucket_policy, iam_map, worm_locked=True)
        deks = SimulatedS3Bucket(DEKS_BUCKET_ARN, self.deks_bucket_policy, iam_map, worm_locked=False)

        ledger_prefix = self.outputs["ledger_full_prefix"]
        idlink_prefix = self.outputs["identity_link_full_prefix"]
        dek_prefix = self.outputs["dek_full_prefix"]
        purpose = self.outputs["encryption_context_purpose"]

        # 1. Write clear pseudonymous AccountLedger (#352, AuthEpoch=1, zero PII) into WORM kern_blobs.
        ledger_doc = {
            "schema": "nexus.store2.account-ledger/v1",
            "factory": FACTORY,
            "auth_epoch": 1,
            "accounts": [
                {"subject_pseudonym": "sub-1", "roles": ["sachbearbeiter"], "unit": "vertrieb"},
                {"subject_pseudonym": "sub-2", "roles": ["pruefer"], "unit": "revision"},
            ],
        }
        ledger_bytes = json.dumps(ledger_doc, sort_keys=True).encode("utf-8")
        ledger_sha256 = hashlib.sha256(ledger_bytes).hexdigest()
        ledger_key = f"{ledger_prefix}epoch-0001-{ledger_sha256}.json"
        blobs.put_object(KERNEL_ROLE_ARN, ledger_key, ledger_bytes)

        # 2. Provision per-subject DEKs & write client-side encrypted IdentityLinkBlobs (#294) for sub-1 and sub-2.
        def write_identity_link(subject_id: str, pii_record: dict) -> tuple[str, str]:
            enc_ctx = {
                "nexus:purpose": purpose,
                "nexus:installation": INSTALLATION,
                "nexus:factory": FACTORY,
                "nexus:subject": subject_id,
            }
            dek_plain, dek_wrapped = kms.generate_data_key(KERNEL_ROLE_ARN, enc_ctx)
            dek_key = f"{dek_prefix}{subject_id}.dek"
            deks.put_object(KERNEL_ROLE_ARN, dek_key, dek_wrapped)
            aad = f"{INSTALLATION}|{FACTORY}|{subject_id}|identity-link".encode("utf-8")
            envelope_bytes = json.dumps(aead_seal(dek_plain, json.dumps(pii_record).encode("utf-8"), aad)).encode("utf-8")
            blob_key = f"{idlink_prefix}{hashlib.sha256(envelope_bytes).hexdigest()}.enc"
            blobs.put_object(KERNEL_ROLE_ARN, blob_key, envelope_bytes)
            return dek_key, blob_key

        sub1_dek_key, sub1_blob_key = write_identity_link("sub-1", {"person_id": "p-0001", "display_name": "Alice Example"})
        sub2_dek_key, sub2_blob_key = write_identity_link("sub-2", {"person_id": "p-0002", "display_name": "Bob Example"})

        # Concurrent replica attempting to overwrite sub-1's active DEK hits 412 Precondition Failed (If-None-Match: *).
        with self.assertRaises(PreconditionFailedError):
            deks.put_object(KERNEL_ROLE_ARN, sub1_dek_key, b"overwrite-attempt", if_none_match="*")

        # 3. Verify pre-shredding access boundaries:
        # 3a. Kernel-node can unwrap sub-1 DEK and recover IdentityLinkBlob plaintext.
        def read_identity_link(subject_id: str, dek_key: str, blob_key: str) -> dict:
            enc_ctx = {
                "nexus:purpose": purpose,
                "nexus:installation": INSTALLATION,
                "nexus:factory": FACTORY,
                "nexus:subject": subject_id,
            }
            dek_plain = kms.decrypt(KERNEL_ROLE_ARN, deks.get_object(KERNEL_ROLE_ARN, dek_key), enc_ctx)
            aad = f"{INSTALLATION}|{FACTORY}|{subject_id}|identity-link".encode("utf-8")
            return json.loads(aead_open(dek_plain, json.loads(blobs.get_object(KERNEL_ROLE_ARN, blob_key).decode("utf-8")), aad).decode("utf-8"))

        self.assertEqual(read_identity_link("sub-1", sub1_dek_key, sub1_blob_key)["person_id"], "p-0001")
        self.assertEqual(read_identity_link("sub-2", sub2_dek_key, sub2_blob_key)["person_id"], "p-0002")

        # Cross-subject KMS unwrap with mismatched nexus:subject fails cryptographically!
        with self.assertRaises(ValueError):
            kms.decrypt(
                KERNEL_ROLE_ARN,
                deks.get_object(KERNEL_ROLE_ARN, sub1_dek_key),
                {"nexus:purpose": purpose, "nexus:installation": INSTALLATION, "nexus:factory": FACTORY, "nexus:subject": "sub-2"},
            )

        # 3b. Off-host D17 witness replays AccountLedger cleanly, while denied IdentityLinkBlob, DEK bucket, and DEK KMS!
        witness_ledger_keys = blobs.list_objects(WITNESS_ROLE_ARN, prefix=ledger_prefix)
        self.assertEqual(witness_ledger_keys, [ledger_key])
        replayed_before = blobs.get_object(WITNESS_ROLE_ARN, ledger_key)
        self.assertEqual(hashlib.sha256(replayed_before).hexdigest(), ledger_sha256)
        self.assertEqual(json.loads(replayed_before.decode("utf-8"))["auth_epoch"], 1)

        with self.assertRaises(AccessDeniedError):
            blobs.get_object(WITNESS_ROLE_ARN, sub1_blob_key)
        with self.assertRaises(AccessDeniedError):
            blobs.list_objects(WITNESS_ROLE_ARN, prefix=idlink_prefix)
        with self.assertRaises(AccessDeniedError):
            deks.get_object(WITNESS_ROLE_ARN, sub1_dek_key)
        with self.assertRaises(AccessDeniedError):
            deks.list_objects(WITNESS_ROLE_ARN, prefix=dek_prefix)
        with self.assertRaises(AccessDeniedError):
            kms.decrypt(
                WITNESS_ROLE_ARN,
                deks.objects[sub1_dek_key],
                {"nexus:purpose": purpose, "nexus:installation": INSTALLATION, "nexus:factory": FACTORY, "nexus:subject": "sub-1"},
            )

        # 4. GDPR Art. 17 crypto-shredding of sub-1:
        # 4a. WORM kern_blobs forbids deleting either IdentityLinkBlob or AccountLedger (both IAM + bucket policy).
        with self.assertRaises(AccessDeniedError):
            blobs.delete_object(KERNEL_ROLE_ARN, sub1_blob_key)
        with self.assertRaises(AccessDeniedError):
            blobs.delete_object(KERNEL_ROLE_ARN, ledger_key)

        # 4b. Deleting sub-1's wrapped DEK in unversioned non-WORM kern_subject_deks SUCCEEDS permanently.
        deks.delete_object(KERNEL_ROLE_ARN, sub1_dek_key)
        self.assertNotIn(sub1_dek_key, deks.objects)

        # 5. Post-shredding separation verification:
        # 5a. sub-1's WORM IdentityLinkBlob ciphertext remains intact in kern_blobs, contains zero PII, and is unrecoverable.
        raw_sub1_ct = blobs.get_object(KERNEL_ROLE_ARN, sub1_blob_key)
        self.assertNotIn(b"p-0001", raw_sub1_ct)
        self.assertNotIn(b"Alice", raw_sub1_ct)
        with self.assertRaises(NoSuchKeyError):
            read_identity_link("sub-1", sub1_dek_key, sub1_blob_key)
        # Trying sub-2's live DEK against sub-1's ciphertext fails AEAD authentication tag verification.
        sub2_dek_plain = kms.decrypt(
            KERNEL_ROLE_ARN,
            deks.get_object(KERNEL_ROLE_ARN, sub2_dek_key),
            {"nexus:purpose": purpose, "nexus:installation": INSTALLATION, "nexus:factory": FACTORY, "nexus:subject": "sub-2"},
        )
        with self.assertRaises(ValueError):
            aead_open(sub2_dek_plain, json.loads(raw_sub1_ct.decode("utf-8")), f"{INSTALLATION}|{FACTORY}|sub-1|identity-link".encode("utf-8"))

        # 5b. sub-2's IdentityLinkBlob remains 100% decryptable (per-subject isolation!).
        self.assertEqual(read_identity_link("sub-2", sub2_dek_key, sub2_blob_key)["person_id"], "p-0002")

        # 5c. AccountLedger in WORM kern_blobs remains byte-for-byte intact and passes off-host D17 witness replay!
        replayed_after = blobs.get_object(WITNESS_ROLE_ARN, ledger_key)
        self.assertEqual(replayed_after, replayed_before)
        self.assertEqual(hashlib.sha256(replayed_after).hexdigest(), ledger_sha256)
        self.assertEqual(json.loads(replayed_after.decode("utf-8"))["accounts"][0]["subject_pseudonym"], "sub-1")


if __name__ == "__main__":
    unittest.main()
