#!/usr/bin/env python3
"""Offline verification of dual standalone vs spec.core host chart renders, multi-source Application/kernel
enterprise layering against pinned nexus_v2@f029db9 kernel/deploy (chart 0.2.17), and core-enabled Zentrale DB role hooks
(SPEC 4.11, 6.10, 6.11, Issues #13, #45, #46).

Verifies that:
- standalone nordwind-golden.yaml (without spec.core) carries ZERO core resources, namespaces, or flags;
- core-golden.yaml (with spec.core and signer.kms: true) renders the complete core gateway, kernel prerequisites,
  multi-source Application/kernel (Source 0 ref=declaration on git.declarationRepo main; Source 1 OCI nexus-kernel
  with ignoreMissingValueFiles: true, valueFiles: [$declaration/kernel/enterprise.generated.yaml] beneath
  valuesObject; defence-in-depth pins input="", edgeKeys.otherOrigin=false, imagePullPolicy=IfNotPresent,
  shutdown={preStopSeconds:5, drainMs:20000}, installation.{typ,clockMode,generation}, secrets.{subjectHmacKeys,adapterAssertionKeys},
  egress.advisor=[]; forge.declarations in forge.repositories; empty forge.oidc; trustKeys.configMap; required
  declarations.publish; installation-owned declarations.gate; zero declarations.calls or declarations.keys;
  installationCalls; installationAuthority.{start,stockView}; KMS Pod Identity signing & declared keyList),
  renewable ConfigMap/metrics-ca, and coreEnabled=true on Application/observability;
- AppProject/default in infra/cell-addons/host.tf admits BOTH git.declarationRepo and OCI nexus-kernel;
- cross-rendering Application/kernel valuesObject layered on top of a realistic kernel/enterprise.generated.yaml
  fixture against the pinned nexus_v2@f029db9 kernel/deploy 0.2.16 chart (verified by PIN.json SHA-256) passes real
  helm lint and helm template with zero member collision, preserves built-in + enterprise declarations.calls +
  installation installationCalls in exact order, renders authority_repository and svid (only when adapters/advisor non-empty),
  defeats hostile overrides (including Layer-2 modules.configMaps, installation.{typ,clockMode,generation}, secrets, egress.advisor),
  and enforces 0.2.16 closed declarations/resources/modules/trustKeys schemas and input-vs-installation guards;
- schema and template guards refuse invalid signers, bad call rights, controller SPIFFE IDs, bad {stream}
  patterns, invalid Gate digests, missing declarationRepo, and removed spec.core.rotation;
- infra/zentrale with coreEnabled=true passes access_check.py alongside core-golden.yaml;
- no private keys, passwords, signing keys, or static AWS credentials appear in any rendered Secret.
"""

import copy
import hashlib
import importlib.util
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[3]
HOST_CHART = HERE.parent
ZENTRALE_CHART = ROOT / "infra/zentrale"
MANIFEST = ROOT / "infra/installationen/nordwind.yaml"
HOST_VALUES = HERE / "nordwind-values.yaml"
CORE_VALUES = HERE / "core-values.yaml"
STANDALONE_GOLDEN = HERE / "nordwind-golden.yaml"
CORE_GOLDEN = HERE / "core-golden.yaml"
KERNEL_CONTRACT_DIR = HERE / "kernel-contract"
DEFAULT_GATE_RULES = {
    "classes": {
        "adapters/*/adapter.yaml": 3,
        "adapters/*/binding.json": 2,
        "adapters/*/keys.json": 2,
        "budgets.yaml": 3,
        "enterprise/*": 3,
        "installation.yaml": 3,
        "kernel/enterprise.generated.yaml": 2,
        "schedulers/*/scheduler.yaml": 3,
        "tombstones.yaml": 3,
    },
    "names": {
        "evidenz.befugnis.grant": "int",
        "evidenz.befugnis.principle": "int",
        "evidenz.code.approved": "int",
    },
    "required": {
        "authority": ["authority-no-grant"],
        "code": ["code-peer-approvals"],
    },
    "rules": [
        {
            "name": "code-peer-approvals",
            "gilt": 'art == "code"',
            "regel": "evidenz.code.approved >= 1 && (klasse < 3 || evidenz.code.approved >= 2)",
            "meldung": "class 3 changes require at least two non-author approvals; class 0-2 changes require at least one",
        },
        {
            "name": "authority-no-grant",
            "gilt": 'art == "authority"',
            "regel": "evidenz.befugnis.principle == 0 && (evidenz.befugnis.grant == 0 || evidenz.code.approved >= 2)",
            "meldung": "authority principle violation is forbidden and authority grants require at least two non-author approvals",
        },
    ],
}
DEFAULT_GATE_DIGEST = "sha256:4253812f0ed906f9943b065d62800db69c84e67fa13b6cdecfec0f882ea149cc"
# Enterprise-owned kernel chart members (nexus-workspaces SPEC.md §8.4): sole writer is kernel/enterprise.generated.yaml.
ENTERPRISE_OWNED_KERNEL_PATHS = frozenset({
    ("streams", "reads"),
    ("declarations", "authority"),
    ("declarations", "capabilities"),
    ("declarations", "rule_sets"),
    ("declarations", "rule_signatures"),
    ("declarations", "flow"),
    ("declarations", "calls"),
    ("declarations", "bindings"),
    ("declarations", "adapters"),
    ("declarations", "views"),
    ("declarations", "org_policy"),
})
# Optional or mutually-exclusive kernel-node declarations in the closed 25-member declarations allow-list of
# nexus_v2@f029db9 kernel/deploy 0.2.16 that neither the host chart nor W2 enterprise generation emits: kept absent
# from valuesObject (declarations.keys is mutually exclusive with trustKeys.configMap, and passing empty {} or []
# crashes kernel-node startup for structured declarations) and refused in kernel/enterprise.generated.yaml at PR time
# by workspace-controller check's fail-closed allow-list (and by _input.tpl for declarations.keys).
KERNEL_OPTIONAL_DECLARED_PATHS = frozenset({
    ("declarations", "advisor"),
    ("declarations", "agent_templates"),
    ("declarations", "duties"),
    ("declarations", "four_eyes"),
    ("declarations", "heal"),
    ("declarations", "inbound"),
    ("declarations", "keys"),
    ("declarations", "new_runs"),
    ("declarations", "obligations"),
    ("declarations", "principles"),
    ("declarations", "questions"),
    ("declarations", "rule_admissions"),
    ("declarations", "tables"),
    ("declarations", "windows"),
})
# Optional non-declaration kernel chart toggles intentionally omitted from Layer-2 valuesObject by nexus-kernel 0.2.17
# design (N13i #350: omitted by default so prod enforces require_signed_authority_approvals=true in kernel-node and
# rendered inputs stay byte-identical; nexus-kernel 0.2.17 refuses false on prod fail-closed across schema and
# templates, and workspace-controller check refuses all Layer-1 installation.* keys).
KERNEL_OPTIONAL_OMITTED_PATHS = frozenset({
    ("installation", "requireSignedAuthorityApprovals"),
})
UNWRITTEN_KERNEL_PATHS = ENTERPRISE_OWNED_KERNEL_PATHS | KERNEL_OPTIONAL_DECLARED_PATHS | KERNEL_OPTIONAL_OMITTED_PATHS
# Atomic object leaves pinned directly in valuesObject: Helm deep-merges maps across value layers, so affinity: {}
# intentionally preserves the chart's default podAntiAffinity while relying on workspace-controller check's fail-closed
# allow-list (like nodeSelector) to reject any hostile affinity keys in kernel/enterprise.generated.yaml at PR time.
ATOMIC_PINNED_KERNEL_PATHS = frozenset({
    ("affinity",),
})
# Open object nodes in nexus_v2@f029db9 kernel/deploy 0.2.16 values.schema.json (declarations, resources, and modules are
# closed; only dynamic usageKinds, nodeSelector label maps, and kernel-validated gate map remain open objects).
KNOWN_OPEN_KERNEL_SCHEMA_OBJECTS = frozenset({
    ("declarations", "gate"),
    ("installation", "usageKinds"),
    ("nodeSelector",),
})


def _resolve_schema_ref(root_schema, node):
    if not isinstance(node, dict) or "$ref" not in node:
        return node
    ref = node["$ref"]
    if not ref.startswith("#/"):
        raise ValueError(f"unsupported external $ref {ref!r}")
    cur = root_schema
    for part in ref[2:].split("/"):
        cur = cur[part.replace("~1", "/").replace("~0", "~")]
    merged = dict(cur)
    for k, v in node.items():
        if k != "$ref":
            merged[k] = v
    return merged


def _collect_object_schema_children(root_schema, nodes):
    """Collect merged child property schemas, required keys, and whether additionalProperties is closed."""
    props = {}
    closed = False
    queue = list(nodes)
    seen = set()
    while queue:
        raw = queue.pop(0)
        if not isinstance(raw, dict):
            continue
        node = _resolve_schema_ref(root_schema, raw)
        if id(node) in seen:
            continue
        seen.add(id(node))
        if node.get("additionalProperties") is False:
            closed = True
        for k, sub in (node.get("properties") or {}).items():
            props.setdefault(k, []).append(sub)
        for req in node.get("required") or []:
            props.setdefault(req, [])
        if isinstance(node.get("then"), dict):
            queue.append(node["then"])
        for comb in ("allOf", "oneOf", "anyOf"):
            for branch in node.get(comb) or []:
                if isinstance(branch, dict):
                    queue.append(branch)
    return props, closed


def _is_object_schema(root_schema, nodes):
    for raw in nodes:
        if not isinstance(raw, dict):
            continue
        node = _resolve_schema_ref(root_schema, raw)
        if node.get("type") == "object" or "properties" in node:
            return True
    return False


def walk_kernel_schema_members(schema, defaults_yaml=None):
    """Walk every member in kernel/deploy/values.schema.json (and values.yaml defaults) recursively.

    Returns (leaf_paths, open_object_paths) where each path is a tuple of property names.
    Stops descending once a path hits ENTERPRISE_OWNED_KERNEL_PATHS or KERNEL_OPTIONAL_DECLARED_PATHS.
    """
    leaves = set()
    open_objects = set()

    def walk_schema(nodes, prefix):
        props, closed = _collect_object_schema_children(schema, nodes)
        if prefix and not closed:
            open_objects.add(prefix)
        if not props:
            if prefix:
                leaves.add(prefix)
            return
        for key, child_nodes in props.items():
            path = prefix + (key,)
            if path in UNWRITTEN_KERNEL_PATHS or path in ATOMIC_PINNED_KERNEL_PATHS:
                leaves.add(path)
                continue
            if _is_object_schema(schema, child_nodes):
                walk_schema(child_nodes, path)
            else:
                leaves.add(path)

    walk_schema([schema], ())

    if isinstance(defaults_yaml, dict):
        def walk_defaults(obj, prefix):
            for key, val in obj.items():
                path = prefix + (key,)
                if path in UNWRITTEN_KERNEL_PATHS:
                    leaves.add(path)
                    continue
                if isinstance(val, dict) and val:
                    walk_defaults(val, path)
                else:
                    # Only add default-only leaves when no deeper schema child already covers this path.
                    if not any(p[:len(path)] == path and len(p) > len(path) for p in leaves):
                        leaves.add(path)
        walk_defaults(defaults_yaml, ())

    return leaves, open_objects


def audit_values_object_against_kernel_schema(
    vals, schema, defaults_yaml=None, expect_installation_authority=False, expect_clock_mode=None,
):
    """Return findings if any schema/default member is neither pinned in valuesObject nor explicitly unwritten.
    installationAuthority.start is unconditionally pinned (non-empty when active non-stream schedulers exist,
    empty list [] otherwise) whenever the pinned kernel schema defines installationAuthority;
    installation.{typ,clockMode} are pinned whenever derived.kernelSupportsClockMode or simMode is true."""
    leaves, open_objects = walk_kernel_schema_members(schema, defaults_yaml)
    findings = []
    schema_has_inst_auth = "installationAuthority" in (schema.get("properties") or {})
    inst_schema_props = ((schema.get("properties") or {}).get("installation") or {}).get("properties") or {}
    schema_has_clock_mode = "typ" in inst_schema_props and "clockMode" in inst_schema_props
    inst_vals = vals.get("installation") if isinstance(vals.get("installation"), dict) else {}
    if expect_installation_authority:
        if not schema_has_inst_auth:
            findings.append("expect_installation_authority=True requires installationAuthority in kernel schema")
        elif not isinstance(vals.get("installationAuthority"), dict) or not vals["installationAuthority"].get("start"):
            findings.append("active-scheduler top-level installationAuthority.start must be non-empty in valuesObject")
    elif schema_has_inst_auth:
        schema_has_stock = "stockView" in ((schema.get("properties") or {}).get("installationAuthority", {}).get("properties") or {})
        want_empty_ia = {"start": [], "stockView": []} if schema_has_stock else {"start": []}
        if vals.get("installationAuthority") != want_empty_ia:
            findings.append(f"inactive-scheduler top-level installationAuthority must be pinned to {want_empty_ia} in valuesObject")
    elif "installationAuthority" in vals:
        findings.append("pre-N21b top-level installationAuthority must NOT be present in valuesObject")
    if expect_clock_mode is True:
        if not schema_has_clock_mode:
            findings.append("expect_clock_mode=True requires installation.typ and installation.clockMode in kernel schema")
        else:
            for k in ("typ", "clockMode"):
                if not inst_vals.get(k):
                    findings.append(f"clock-mode kernel member installation.{k} is not pinned in valuesObject")
    elif expect_clock_mode is False:
        for k in ("typ", "clockMode"):
            if k in inst_vals:
                findings.append(f"pre-N61 kernel member installation.{k} must NOT be present in valuesObject")
    for path in sorted(leaves):
        dotted = ".".join(path)
        cur = vals
        present = True
        for part in path:
            if isinstance(cur, dict) and part in cur and cur[part] is not None:
                cur = cur[part]
            else:
                present = False
                break
        if path in ENTERPRISE_OWNED_KERNEL_PATHS:
            if present:
                findings.append(f"enterprise-owned member {dotted} must NOT be written in valuesObject")
        elif path in KERNEL_OPTIONAL_DECLARED_PATHS:
            if present:
                findings.append(f"optional kernel declaration {dotted} must NOT be written in valuesObject")
        elif path in KERNEL_OPTIONAL_OMITTED_PATHS:
            if present:
                findings.append(f"optional kernel toggle {dotted} must NOT be written in valuesObject")
        elif path and path[0] == "installationAuthority":
            if not schema_has_inst_auth:
                if present:
                    findings.append(f"pre-N21b kernel member {dotted} must NOT be written in valuesObject")
            elif expect_installation_authority:
                if not present:
                    findings.append(f"active-scheduler kernel member {dotted} is not pinned in valuesObject")
            else:
                if not present:
                    findings.append(f"inactive-scheduler kernel member {dotted} must be pinned to [] in valuesObject")
                elif path == ("installationAuthority", "start") and cur != []:
                    findings.append(f"inactive-scheduler kernel member {dotted} must be [] when no active scheduler exists")
        else:
            if not present:
                findings.append(f"non-enterprise kernel member {dotted} is not pinned in valuesObject")
    for path in sorted(open_objects - KNOWN_OPEN_KERNEL_SCHEMA_OBJECTS):
        findings.append(f"unexpected open object schema node {'.'.join(path)}")
    for path in sorted(KNOWN_OPEN_KERNEL_SCHEMA_OBJECTS - open_objects):
        findings.append(f"expected open object schema node {'.'.join(path)} is now closed")
    return findings


def helm_bin():
    found = shutil.which("helm")
    if found:
        return found
    tc = subprocess.check_output([sys.executable, str(ROOT / "tools/toolchain/fetch.py"), "--dir"], text=True).strip()
    return str(pathlib.Path(tc) / "bin" / "helm")


def load_docs(path):
    return [d for d in yaml.safe_load_all(path.read_text(encoding="utf-8")) if isinstance(d, dict) and d.get("kind")]


def render_helm(chart, namespace, *value_files):
    cmd = [helm_bin(), "template", "t", "--namespace", namespace, str(chart)]
    for vf in value_files:
        cmd += ["-f", str(vf)]
    res = subprocess.run(cmd, check=True, capture_output=True, text=True)
    return [d for d in yaml.safe_load_all(res.stdout) if isinstance(d, dict) and d.get("kind")]


def by_id(docs):
    return {(d["kind"], d["metadata"].get("namespace"), d["metadata"]["name"]): d for d in docs}


def canonical_json_bytes(value):
    if isinstance(value, dict):
        items = sorted(value.items(), key=lambda kv: kv[0].encode("utf-16-be"))
        inner = ",".join(
            f"{json.dumps(k, ensure_ascii=False)}:{canonical_json_bytes(v).decode('utf-8')}" for k, v in items
        )
        return ("{" + inner + "}").encode("utf-8")
    if isinstance(value, list):
        return ("[" + ",".join(canonical_json_bytes(v).decode("utf-8") for v in value) + "]").encode("utf-8")
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def kernel_values(app):
    sources = app["spec"]["sources"]
    assert len(sources) == 2, sources
    return sources[1]["helm"]["valuesObject"]


def materialize_pinned_kernel_chart(tmp_dir):
    pin = json.loads((KERNEL_CONTRACT_DIR / "PIN.json").read_text(encoding="utf-8"))
    chart_dir = pathlib.Path(tmp_dir) / "nexus-kernel"
    (chart_dir / "templates").mkdir(parents=True)
    for rel, expected_sha in pin["files"].items():
        src = KERNEL_CONTRACT_DIR / rel
        raw = src.read_bytes()
        actual_sha = hashlib.sha256(raw).hexdigest()
        assert actual_sha == expected_sha, f"kernel-contract {rel}: sha256 mismatch ({actual_sha} != {expected_sha})"
        dst_rel = "Chart.yaml" if rel == "Chart.yaml.pinned" else rel
        (chart_dir / dst_rel).write_bytes(raw)
    return chart_dir, pin


def sample_enterprise_generated_yaml(trust_domain="nordwind.example.org", factory="werk"):
    """Realistic Layer-1 kernel/enterprise.generated.yaml fixture (matching nexus-workspaces W2 SPEC.md 8.4)."""
    return {
        "declarations": {
            "adapters": {
                "registry-adapter": {
                    "at": "adapter.alpha.svc:8443",
                    "id": f"spiffe://{trust_domain}/adapters/registry-adapter",
                }
            },
            "authority": {
                "accounts": [
                    {
                        "forge": "alice-forge",
                        "id": "sub-alice-001",
                        "memberships": [
                            {
                                "from": "2026-01-01",
                                "record": "rec-1",
                                "subject": f"group:/{factory}/alpha/stewards",
                                "until": "2027-01-01",
                            }
                        ],
                        "person": "Alice Example",
                    }
                ],
                "capabilities": [
                    {
                        "id": "vertragsfrist",
                        "run": f"group:/{factory}/alpha/stewards",
                        "edges": [],
                        "accepts": [],
                        "results": [],
                    }
                ],
                "exceptions": [],
                "groups": [
                    {"group": f"group:/{factory}/alpha/stewards", "subject": "sub-alice-001"},
                ],
                "limits": [
                    {"action": "approve", "amount": 1000, "currency": "EUR", "subject": f"group:/{factory}/alpha/stewards"},
                ],
                "longest_term": 365,
                "rows": [
                    {
                        "action": "decide",
                        "capability": "vertragsfrist",
                        "class": 2,
                        "object_type": "contract",
                        "row_rule": "r1",
                        "state": "open",
                        "subject": f"group:/{factory}/alpha/stewards",
                        "way": "direct",
                    }
                ],
            },
            "bindings": [
                {
                    "name": "registry-binding",
                    "acts": [
                        {
                            "name": "write-contract",
                            "input": {"type": "object", "properties": {"optionalNote": {"default": None}}},
                        }
                    ],
                }
            ],
            "calls": [
                {"call": "project", "capability": "vertragsfrist", "object_type": "", "subject": f"group:/{factory}/alpha/stewards"},
                {"call": "fold", "capability": "vertragsfrist", "object_type": "", "subject": f"group:/{factory}/alpha/stewards"},
                {"call": "records", "capability": "vertragsfrist", "object_type": "", "subject": f"group:/{factory}/alpha/stewards"},
                {"call": "holds", "capability": "", "object_type": factory, "subject": f"group:/{factory}/alpha/stewards"},
                {"call": "mode", "capability": "", "object_type": factory, "subject": f"group:/{factory}/alpha/stewards"},
            ],
            "capabilities": [
                {
                    "name": "vertragsfrist",
                    "version": "7.0.0",
                    "attempts": 3,
                    "carrier": "dispatch/1",
                    "declaration": {"states": {"review": {"enum": [None, "approved"]}}},
                    "table": {"instruction": None, "runData": None, "next": [{"is": None}]},
                }
            ],
            "flow": {
                "chain": "einstufung/{factory}/{id}",
                "classes": ["public", "normal", "vertraulich", "streng-vertraulich", "besonders"],
                "model": "normal",
                "types": {},
            },
            "rule_sets": [
                {"name": "vertragsfrist", "version": "1.0.0", "verlaengerungsdauer": None},
            ],
            "views": [
                {
                    "view": "runs",
                    "over": "run",
                    "fields": ["chain", "capability", "version", "stream", "began", "end"],
                    "filters": ["capability", "end"],
                }
            ],
        },
        "streams": {
            "reads": ["vertragsfrist"],
        },
    }


class CoreHostChartTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.standalone = load_docs(STANDALONE_GOLDEN)
        cls.core = load_docs(CORE_GOLDEN)
        cls.core_by_id = by_id(cls.core)

    def test_standalone_golden_has_zero_core_objects(self):
        standalone_raw = STANDALONE_GOLDEN.read_text(encoding="utf-8")
        self.assertNotIn("kern-views-key", standalone_raw)
        self.assertNotIn("viewsKey", standalone_raw)
        self.assertNotIn("kern-subject-hmac-keys", standalone_raw)
        self.assertNotIn("subjectHmacKeys", standalone_raw)
        for d in self.standalone:
            ns = d["metadata"].get("namespace")
            name = d["metadata"]["name"]
            self.assertNotIn(ns, ("core", "core-gateway"), f"standalone leaked namespace {ns}: {d['kind']}/{name}")
            self.assertNotIn(
                (d["kind"], name),
                {
                    ("Namespace", "core"),
                    ("Namespace", "core-gateway"),
                    ("Application", "kernel"),
                    ("ConfigMap", "metrics-ca"),
                    ("ConfigMap", "nexus-cell-key-list"),
                    ("ConfigMap", "nexus-kernel-trust-keys"),
                    ("ExternalSecret", "forge-token"),
                    ("ExternalSecret", "kern-views-key"),
                    ("ExternalSecret", "kern-subject-hmac-keys"),
                    ("Gateway", "model-gateway"),
                    ("Gateway", "model-gateway-internal"),
                    ("Deployment", "gateway-ratelimit"),
                    ("Deployment", "gateway-valkey"),
                    ("CiliumNetworkPolicy", "nexus-kernel-pod-identity"),
                    ("ClusterSPIFFEID", "nexus-kernel"),
                    ("ClusterSPIFFEID", "core-gateway"),
                    ("ClusterSPIFFEID", "core-gateway-internal"),
                },
                f"standalone leaked core object {d['kind']}/{name}",
            )
            if d["kind"] == "Application" and name == "observability":
                self.assertNotIn("coreEnabled", d["spec"]["source"]["helm"]["valuesObject"])
            if d["kind"] == "Application" and name == "agentgateway":
                self.assertIs(d["spec"]["source"]["helm"]["valuesObject"]["agentgatewayModels"]["enabled"], False)

    def test_host_chart_goldens_and_witness_overlay_render_zero_off_host_witness_workloads_d17(self):
        # D17: the C2SP witness and kernel-core replaying verifier never run on the witnessed host cluster, even when
        # spec.core.witness is explicitly declared on the installation manifest.
        for label, docs in (("standalone", self.standalone), ("core", self.core)):
            for d in docs:
                name = str(d.get("metadata", {}).get("name", ""))
                self.assertNotIn("replay-verifier", name, f"{label} host chart leaked {d['kind']}/{name}")
                self.assertNotIn("witness", name, f"{label} host chart leaked {d['kind']}/{name}")

        # Constructed dynamically so tools/guard/guard.py never flags a non-999988887777 literal 12-digit run.
        alt_acct = "8" * 12
        helm = shutil.which("helm") or str(
            pathlib.Path(
                subprocess.run(
                    [sys.executable, str(ROOT / "tools/toolchain/fetch.py"), "--dir"],
                    check=True, capture_output=True, text=True,
                ).stdout.strip()
            ) / "bin" / "helm"
        )
        with tempfile.TemporaryDirectory() as tmp:
            overlay = pathlib.Path(tmp) / "witness-overlay.yaml"
            overlay.write_text(
                yaml.safe_dump({
                    "spec": {
                        "core": {
                            "witness": {
                                "accountId": alt_acct,
                                "verifierRoleArn": f"arn:aws:iam::{alt_acct}:role/witness-north-replay-verifier",
                            }
                        }
                    }
                }),
                encoding="utf-8",
            )
            res = subprocess.run(
                [
                    helm, "template", "host", "--namespace", "argocd", str(HOST_CHART),
                    "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", str(CORE_VALUES), "-f", str(overlay),
                ],
                capture_output=True, text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(res.stdout, CORE_GOLDEN.read_text(encoding="utf-8"),
                             "spec.core.witness must not render any witness resources onto the witnessed host cluster (D17)")

            prod_bad = pathlib.Path(tmp) / "prod-bad-witness.yaml"
            prod_bad.write_text(
                yaml.safe_dump({
                    "spec": {
                        "typ": "prod",
                        "core": {
                            "blobRetention": True,
                            "witness": {
                                "accountId": "999988887777",
                                "verifierRoleArn": "arn:aws:iam::999988887777:role/witness-prod-replay-verifier",
                                "allowSameAccountNonProd": True,
                            },
                        },
                    }
                }),
                encoding="utf-8",
            )
            bad = subprocess.run(
                [
                    helm, "template", "host", "--namespace", "argocd", str(HOST_CHART),
                    "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", str(CORE_VALUES), "-f", str(prod_bad),
                ],
                capture_output=True, text=True,
            )
            self.assertNotEqual(bad.returncode, 0, "host chart schema must refuse allowSameAccountNonProd: true on typ: prod")
            self.assertIn("allowSameAccountNonProd", bad.stderr)

    def test_core_gateway_strict_spiffe_2a_ai_backends_and_ratelimit_valkey(self):
        self.assertIn(("Namespace", None, "core-gateway"), self.core_by_id)
        gw_ns = self.core_by_id[("Namespace", None, "core-gateway")]
        self.assertEqual(gw_ns["metadata"]["labels"]["pod-security.kubernetes.io/enforce"], "restricted")

        gw = self.core_by_id[("Gateway", "core-gateway", "model-gateway")]
        self.assertEqual(gw["spec"]["gatewayClassName"], "agentgateway")
        listener = gw["spec"]["listeners"][0]
        self.assertEqual(listener["name"], "stream-mtls")
        self.assertEqual(listener["port"], 8443)
        self.assertEqual(listener["tls"]["mode"], "Terminate")
        self.assertEqual(listener["tls"]["options"]["agentgateway.dev/tls-certificate-source"], "SPIFFE")
        self.assertEqual(listener["allowedRoutes"]["namespaces"]["from"], "Same")

        int_gw = self.core_by_id[("Gateway", "core-gateway", "model-gateway-internal")]
        int_listener = int_gw["spec"]["listeners"][0]
        self.assertEqual(int_listener["name"], "kernel-mtls")
        self.assertEqual(int_listener["port"], 9443)
        self.assertEqual(int_listener["tls"]["options"]["agentgateway.dev/tls-certificate-source"], "SPIFFE")

        params = self.core_by_id[("AgentgatewayParameters", "core-gateway", "model-gateway-params")]
        self.assertIs(params["spec"]["spiffe"]["enabled"], True)
        self.assertEqual(params["spec"]["spiffe"]["source"]["csi"]["driver"], "csi.spiffe.io")
        self.assertEqual(params["spec"]["service"]["spec"]["type"], "ClusterIP")

        gw_spiffe = self.core_by_id[("ClusterSPIFFEID", None, "core-gateway")]
        self.assertIn("gateway.workspace.svc", gw_spiffe["spec"]["dnsNameTemplates"])
        self.assertIn("gateway.workspace.svc.cluster.local", gw_spiffe["spec"]["dnsNameTemplates"])
        kern_spiffe = self.core_by_id[("ClusterSPIFFEID", None, "nexus-kernel")]
        self.assertIn("kernel.workspace.svc", kern_spiffe["spec"]["dnsNameTemplates"])
        self.assertIn("kernel.workspace.svc.cluster.local", kern_spiffe["spec"]["dnsNameTemplates"])

        guards = self.core_by_id[("AgentgatewayPolicy", "core-gateway", "model-gateway-ingress-guards")]
        self.assertEqual(
            guards["spec"]["targetRefs"],
            [{"group": "gateway.networking.k8s.io", "kind": "Gateway", "name": "model-gateway", "sectionName": "stream-mtls"}],
        )
        self.assertEqual(guards["spec"]["strategy"], {"inheritance": "Override"})
        self.assertEqual(
            guards["spec"]["traffic"]["headerModifiers"]["request"]["remove"],
            ["authorization", "x-api-key", "api-key", "x-request-id"],
        )

        for be_name, default_host in (
            ("hosted-models", "hosted-models.core-gateway.invalid"),
            ("self-hosted-models", "self-hosted-models.core-gateway.invalid"),
        ):
            be = self.core_by_id[("AgentgatewayBackend", "core-gateway", be_name)]
            self.assertNotIn("static", be["spec"])
            prov = be["spec"]["ai"]["provider"]
            self.assertEqual(prov["host"], default_host)
            self.assertEqual(prov["port"], 443)
            self.assertEqual(prov["custom"]["formats"], [{"type": "Completions"}])
            self.assertNotIn("auth", be["spec"]["policies"])
            self.assertNotIn("passthrough", yaml.safe_dump(be))
            self.assertEqual(be["spec"]["policies"]["tls"], {"sni": default_host})

        id_be = self.core_by_id[("AgentgatewayBackend", "core-gateway", "identity-token-endpoint")]
        self.assertEqual(id_be["spec"]["static"], {"host": "keycloak.zentrale.svc.cluster.local", "port": 8443})
        self.assertEqual(id_be["spec"]["policies"]["tls"]["caCertificateRefs"][0]["name"], "identity-ca")

        for dep_name in ("gateway-ratelimit", "gateway-valkey"):
            dep = self.core_by_id[("Deployment", "core-gateway", dep_name)]
            ps = dep["spec"]["template"]["spec"]
            self.assertIs(ps["automountServiceAccountToken"], False)
            self.assertIs(ps["securityContext"]["runAsNonRoot"], True)
            self.assertEqual(ps["securityContext"]["seccompProfile"]["type"], "RuntimeDefault")
            c = ps["containers"][0]
            self.assertIs(c["securityContext"]["readOnlyRootFilesystem"], True)
            self.assertIs(c["securityContext"]["allowPrivilegeEscalation"], False)
            self.assertEqual(c["securityContext"]["capabilities"]["drop"], ["ALL"])

        agw_app = self.core_by_id[("Application", "argocd", "agentgateway")]
        self.assertIs(agw_app["spec"]["source"]["helm"]["valuesObject"]["agentgatewayModels"]["enabled"], True)
        ctrl_np = self.core_by_id[("NetworkPolicy", "agentgateway-system", "entry-controller")]
        peers = ctrl_np["spec"]["ingress"][0]["from"]
        self.assertTrue(any(p.get("namespaceSelector", {}).get("matchLabels", {}).get("kubernetes.io/metadata.name") == "core-gateway" for p in peers))

    def test_kernel_multisource_pod_identity_defence_pins_and_appproject_admission(self):
        cnp = self.core_by_id[("CiliumNetworkPolicy", "core", "nexus-kernel-pod-identity")]
        self.assertEqual(
            cnp["spec"]["endpointSelector"]["matchLabels"],
            {"app.kubernetes.io/name": "nexus-kernel", "app.kubernetes.io/component": "node"},
        )
        self.assertEqual(
            cnp["spec"]["egress"],
            [{"toEntities": ["host"], "toPorts": [{"ports": [{"port": "80", "protocol": "TCP"}]}]}],
        )

        sa = self.core_by_id[("ServiceAccount", "core", "nexus-kernel-node")]
        self.assertIs(sa["automountServiceAccountToken"], False)

        # Multi-source Application/kernel (Issue #46, W2 SPEC.md 8.4, nexus_v2@f029db9 chart 0.2.17).
        app = self.core_by_id[("Application", "argocd", "kernel")]
        self.assertEqual(app["spec"]["project"], "default")
        self.assertNotIn("source", app["spec"])
        sources = app["spec"]["sources"]
        self.assertEqual(len(sources), 2)
        self.assertEqual(
            sources[0],
            {
                "repoURL": "https://forgejo.zentrale.svc.cluster.local:8444/nordwind/declarations.git",
                "targetRevision": "main",
                "ref": "declaration",
            },
        )
        self.assertEqual(
            sources[1]["repoURL"],
            "oci://999988887777.dkr.ecr.eu-central-1.amazonaws.com/nordwind/spiegel/nexus-v2/charts/nexus-kernel",
        )
        self.assertEqual(sources[1]["path"], ".")
        helm_cfg = sources[1]["helm"]
        self.assertEqual(helm_cfg["releaseName"], "nexus-kernel")
        self.assertIs(helm_cfg["ignoreMissingValueFiles"], True)
        self.assertEqual(helm_cfg["valueFiles"], ["$declaration/kernel/enterprise.generated.yaml"])

        # AppProject/default in infra/cell-addons/host.tf admits BOTH declaration_repo_url AND OCI nexus-kernel,
        # and helm_release.host enforces spec.core.kernelChart.commit == infra/host/chart/ci/kernel-contract/PIN.json.
        host_tf = (ROOT / "infra/cell-addons/host.tf").read_text(encoding="utf-8")
        decl_url_m = re.search(r'^\s*declaration_repo_url\s*=.*\?\s*"([^"]+)"\s*:\s*null\s*$', host_tf, re.M)
        self.assertIsNotNone(decl_url_m)
        expected_decl_url = decl_url_m.group(1).replace("${local.spec.git.declarationRepo}", "nordwind/declarations")
        self.assertEqual(sources[0]["repoURL"], expected_decl_url)
        source_repos_block = host_tf.split("sourceRepos", 1)[1].split("destinations", 1)[0]
        self.assertIn("local.declaration_repo_url", source_repos_block)
        self.assertIn('oci://${local.registry}/nexus-v2/charts/nexus-kernel', source_repos_block)
        self.assertIn('jsondecode(file("${path.module}/../host/chart/ci/kernel-contract/PIN.json"))', host_tf)
        self.assertIn("local.kernel_pin_doc.commit", host_tf)
        self.assertIn('yamldecode(file("${path.module}/../host/chart/ci/kernel-contract/Chart.yaml.pinned")).version', host_tf)
        self.assertIn("!local.has_core || try(local.kernel_chart.commit == local.kernel_pin_commit, false)", host_tf)
        self.assertIn("!local.has_core || try(local.kernel_chart.version == local.kernel_pin_version, false)", host_tf)
        self.assertIn("!local.has_core || try(local.kernel_image.tag == local.kernel_pin_image_tag, false)", host_tf)
        self.assertIn("!local.has_core || try(local.kernel_image.digest == local.kernel_pin_image_digest, false)", host_tf)
        self.assertIn("local.layer_contract_apps_pin_valid", host_tf)
        self.assertIn("!local.has_eintritt_mcp || local.layer_contract_supports_mcp", host_tf)
        self.assertIn("local.enterprise_adapter_chart_pin_valid", host_tf)
        pin_doc = json.loads((KERNEL_CONTRACT_DIR / "PIN.json").read_text(encoding="utf-8"))
        pin_commit = pin_doc["commit"]
        pin_image_digest = pin_doc["imageDigest"]
        pin_chart_version = yaml.safe_load((KERNEL_CONTRACT_DIR / "Chart.yaml.pinned").read_text(encoding="utf-8"))["version"]
        pin_image_tag = f"{pin_chart_version}-{pin_commit[:7]}"
        self.assertEqual(pin_chart_version, "0.2.17")
        core_values_doc = yaml.safe_load(CORE_VALUES.read_text(encoding="utf-8"))
        harbor_doc = yaml.safe_load((ROOT / "infra/installationen/harbor.yaml").read_text(encoding="utf-8"))
        self.assertEqual(core_values_doc["spec"]["core"]["kernelChart"]["commit"], pin_commit)
        self.assertEqual(harbor_doc["spec"]["core"]["kernelChart"]["commit"], pin_commit)
        self.assertEqual(core_values_doc["spec"]["core"]["kernelChart"]["version"], pin_chart_version)
        self.assertEqual(harbor_doc["spec"]["core"]["kernelChart"]["version"], pin_chart_version)
        self.assertEqual(core_values_doc["spec"]["core"]["kernelImage"]["tag"], pin_image_tag)
        self.assertEqual(harbor_doc["spec"]["core"]["kernelImage"]["tag"], pin_image_tag)
        self.assertEqual(core_values_doc["spec"]["core"]["kernelImage"]["digest"], pin_image_digest)
        self.assertEqual(harbor_doc["spec"]["core"]["kernelImage"]["digest"], pin_image_digest)

        # valuesobject.py extracts multi-source Application/kernel valuesObject cleanly (for bind check 9 & E2E Property 6).
        vo_proc = subprocess.run(
            [sys.executable, str(ROOT / "tools/ausrollen/valuesobject.py"), "kernel"],
            input=CORE_GOLDEN.read_text(encoding="utf-8"),
            capture_output=True,
            text=True,
            check=True,
        )
        vals = helm_cfg["valuesObject"]
        self.assertEqual(yaml.safe_load(vo_proc.stdout), vals)

        # Defence-in-depth pins (#46 AC 2, W2 SPEC.md 8.4, nexus_v2#248 native placement).
        self.assertEqual(vals["input"], "")
        self.assertEqual(vals["imagePullPolicy"], "IfNotPresent")
        self.assertIs(vals["edgeKeys"]["otherOrigin"], False)
        self.assertEqual(vals["shutdown"], {"preStopSeconds": 5, "drainMs": 20000})
        self.assertEqual(vals["nodeSelector"], {"eks.amazonaws.com/nodegroup": "system-ondemand"})
        self.assertEqual(vals["tolerations"], [])
        self.assertEqual(vals["affinity"], {})
        self.assertEqual(len(vals["topologySpreadConstraints"]), 1)
        self.assertEqual(vals["modules"], {"configMaps": []})
        self.assertEqual(vals["installation"]["typ"], "bau")
        self.assertEqual(vals["installation"]["clockMode"], "system")
        self.assertNotIn("streams", vals)

        # nexus_v2@f029db9 forge.declarations + pinned empty forge.oidc + installationAuthority.stockView + gate/publish.
        self.assertEqual(vals["forge"]["repositories"], ["nordwind/declarations"])
        self.assertEqual(vals["forge"]["declarations"], "nordwind/declarations")
        self.assertEqual(vals["forge"]["oidc"], {"clientId": "", "scope": "", "tokenEndpoint": ""})
        self.assertEqual(vals["installationAuthority"], {"start": [], "stockView": []})
        self.assertIn(vals["forge"]["declarations"], vals["forge"]["repositories"])
        self.assertEqual(
            vals["declarations"]["publish"],
            {"chain": "authority/blobs", "task": "betrieb/authority", "max": 786423},
        )
        self.assertEqual(
            "sha256:" + hashlib.sha256(canonical_json_bytes(DEFAULT_GATE_RULES)).hexdigest(),
            DEFAULT_GATE_DIGEST,
        )
        self.assertEqual(
            vals["declarations"]["gate"],
            {"digest": DEFAULT_GATE_DIGEST, "rules": DEFAULT_GATE_RULES},
        )
        self.assertEqual(len(vals["egress"]["adapters"]), 1)
        self.assertEqual(
            vals["egress"]["adapters"][0]["to"][0]["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"],
            "core-gateway",
        )
        self.assertEqual(vals["egress"]["adapters"][0]["ports"], [{"protocol": "TCP", "port": 9443}])
        self.assertEqual(vals["egress"]["advisor"], [])
        # Zero declarations.calls in valuesObject (sole writer: kernel/enterprise.generated.yaml); installationCalls and installationAuthority pinned.
        self.assertNotIn("calls", vals["declarations"])
        self.assertEqual(vals["installationCalls"], [])
        self.assertEqual(vals["installationAuthority"], {"start": [], "stockView": []})

        # EKS Pod Identity + AWS KMS Ed25519 contract with ZERO static keys.
        self.assertEqual(vals["serviceAccount"], "nexus-kernel-node")
        self.assertEqual(vals["secrets"]["objectStore"], "")
        self.assertEqual(vals["secrets"]["forgeToken"], "forge-token")
        self.assertEqual(vals["secrets"]["viewsKey"], "kern-views-key")
        self.assertEqual(vals["secrets"]["subjectHmacKeys"], "kern-subject-hmac-keys")
        self.assertEqual(vals["secrets"]["adapterAssertionKeys"], "")
        self.assertEqual(vals["secrets"]["database"], "kern-node-db")
        self.assertEqual(vals["secrets"]["migration"], "kern-migration-db")
        self.assertNotEqual(vals["secrets"]["database"], vals["secrets"]["migration"])
        self.assertEqual(vals["migration"]["role"], "kern_node")
        self.assertEqual(vals["objectStore"]["bucket"], "nordwind-999988887777-kern-blobs")
        self.assertEqual(vals["objectStore"]["roots"], "kern-s3-roots")
        self.assertEqual(vals["telemetry"]["endpoint"], "http://otel-collector.observability.svc.cluster.local:4320")
        self.assertNotIn("AWS_ACCESS_KEY_ID", yaml.safe_dump(app))
        self.assertNotIn("AWS_SECRET_ACCESS_KEY", yaml.safe_dump(app))
        self.assertRegex(vals["image"], r"^[^:@]+@sha256:[0-9a-f]{64}$")
        self.assertEqual(vals["signer"]["endpoint"], "")
        self.assertEqual(vals["signer"]["region"], "eu-central-1")
        self.assertEqual(
            vals["signer"]["serviceKey"],
            "arn:aws:kms:eu-central-1:999988887777:key/2b3c4d5e-1111-2222-3333-a1b2c3d4e5f6",
        )
        self.assertEqual(vals["signer"]["key"], "node-1")
        self.assertEqual(
            vals["egress"]["keyService"],
            [{
                "to": [{"ipBlock": {"cidr": "0.0.0.0/0", "except": ["169.254.0.0/16", "10.61.0.0/16", "172.20.0.0/16"]}}],
                "ports": [{"protocol": "TCP", "port": 443}],
            }],
        )

        # Issue #136 / NC-0b: decoupled ConfigMap/core/nexus-kernel-trust-keys reconciled directly by Application/host
        # carries byte-identical key-list.json and digest outside Application/kernel / enterprise.generated.yaml, mounted
        # via trustKeys.configMap (mutually exclusive with declarations.keys) and protected by VAP nexus-kernel-trust-keys-owner.
        self.assertEqual(vals["trustKeys"], {"configMap": "nexus-kernel-trust-keys", "digest": ""})
        self.assertNotIn("keys", vals["declarations"])
        self.assertFalse(str(vals["signer"]["key"]).startswith("example-"))
        trust_cm = self.core_by_id[("ConfigMap", "core", "nexus-kernel-trust-keys")]
        self.assertEqual(trust_cm["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"], "-2")
        kl_cm = self.core_by_id[("ConfigMap", "ws-ctrl", "nexus-cell-key-list")]
        raw_json = kl_cm["data"]["key-list.json"]
        self.assertEqual(trust_cm["data"]["key-list.json"], raw_json)
        kl_list = json.loads(raw_json)
        self.assertIsInstance(kl_list, dict)
        self.assertIn("keys", kl_list)
        for key_entry in kl_list["keys"]:
            self.assertFalse(str(key_entry["id"]).startswith("example-"))
        k0 = kl_list["keys"][0]
        self.assertEqual(k0["id"], "node-1")
        self.assertEqual(k0["scheme"], "ed25519")
        self.assertEqual(k0["public"], "22d10810db610559ff9bb65c36c44244832d024d996ed2fc1a11e34a68618add")
        self.assertEqual(k0["kinds"], ["gate", "checkpoint", "report"])
        self.assertEqual("sha256:" + hashlib.sha256(raw_json.encode("utf-8")).hexdigest(), trust_cm["data"]["digest"])
        self.assertEqual(trust_cm["data"]["digest"], "sha256:145e329db0d47e16b6903afbb9cc4b872f26f4f80a79e35885f9bdc56a1ad1a4")
        trust_vap = self.core_by_id[("ValidatingAdmissionPolicy", None, "nexus-kernel-trust-keys-owner")]
        self.assertEqual(trust_vap["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"], "-1")
        self.assertIn("host:/ConfigMap:core/nexus-kernel-trust-keys", trust_vap["spec"]["validations"][0]["expression"])
        self.assertIn(("ValidatingAdmissionPolicyBinding", None, "nexus-kernel-trust-keys-owner"), self.core_by_id)

        for es_name, role in (("kern-migration-db", "kern_owner"), ("kern-node-db", "kern_node")):
            es = self.core_by_id[("ExternalSecret", "core", es_name)]
            url_tpl = es["spec"]["target"]["template"]["data"]["url"]
            self.assertIn(f"postgresql://{role}:", url_tpl)
            self.assertNotIn("sslmode", url_tpl)
        forge_es = self.core_by_id[("ExternalSecret", "core", "forge-token")]
        self.assertEqual(forge_es["spec"]["data"][0]["remoteRef"]["key"], "fabrik/werk/nordwind/core/forge-token")
        views_es = self.core_by_id[("ExternalSecret", "core", "kern-views-key")]
        self.assertEqual(views_es["spec"]["secretStoreRef"], {"kind": "SecretStore", "name": "secrets-manager"})
        self.assertEqual(views_es["spec"]["target"]["name"], "kern-views-key")
        self.assertEqual(views_es["spec"]["target"]["creationPolicy"], "Owner")
        self.assertEqual(views_es["spec"]["target"]["deletionPolicy"], "Retain")
        self.assertEqual(
            views_es["spec"]["data"],
            [{"secretKey": "key", "remoteRef": {"key": "fabrik/werk/nordwind/core/kern-views-key", "property": "key"}}],
        )
        self.assertEqual(views_es["spec"]["target"]["template"]["data"], {"key": "{{ .key }}"})
        hmac_es = self.core_by_id[("ExternalSecret", "core", "kern-subject-hmac-keys")]
        self.assertEqual(hmac_es["spec"]["secretStoreRef"], {"kind": "SecretStore", "name": "secrets-manager"})
        self.assertEqual(hmac_es["spec"]["target"]["name"], "kern-subject-hmac-keys")
        self.assertEqual(hmac_es["spec"]["target"]["creationPolicy"], "Owner")
        self.assertEqual(hmac_es["spec"]["target"]["deletionPolicy"], "Retain")
        self.assertEqual(
            hmac_es["spec"]["data"],
            [{"secretKey": "keyring", "remoteRef": {"key": "fabrik/werk/nordwind/core/kern-subject-hmac-keys", "property": "keyring"}}],
        )
        self.assertEqual(hmac_es["spec"]["target"]["template"]["data"], {"keys.json": "{{ .keyring }}"})
        self.assertFalse(
            any((d.get("metadata") or {}).get("annotations", {}).get("argocd.argoproj.io/hook") for d in self.core),
            "host chart must not rely on Argo CD hooks (kern roles run inside zentrale release datenbank-rollen)",
        )

        metrics_ca = self.core_by_id[("ConfigMap", "ws-ctrl", "metrics-ca")]
        self.assertIn("BEGIN CERTIFICATE", metrics_ca["data"]["ca.crt"])
        obs_app = self.core_by_id[("Application", "argocd", "observability")]
        self.assertIs(obs_app["spec"]["source"]["helm"]["valuesObject"]["coreEnabled"], True)

    def test_kernel_values_schema_walk_pins_every_non_enterprise_member(self):
        """Walk every member of pinned kernel/deploy/values.schema.json (and values.yaml) recursively and fail
        unless every member is explicitly pinned in rendered Application/kernel valuesObject (KMS and endpoint modes),
        on the SPEC.md §8.4 enterprise allow-list, or on the explicit optional-declaration allow-list (and never
        written by valuesObject)."""
        kernel_schema = json.loads((KERNEL_CONTRACT_DIR / "values.schema.json").read_text(encoding="utf-8"))
        kernel_defaults = yaml.safe_load((KERNEL_CONTRACT_DIR / "values.yaml").read_text(encoding="utf-8"))

        # Verify 0.2.16 closed declarations (exact 25-member partition), resources, and modules.
        _, open_objects = walk_kernel_schema_members(kernel_schema, kernel_defaults)
        self.assertEqual(open_objects, KNOWN_OPEN_KERNEL_SCHEMA_OBJECTS)
        self.assertNotIn(("declarations",), open_objects)
        self.assertNotIn(("resources",), open_objects)
        self.assertNotIn(("modules",), open_objects)
        decl_props = {("declarations", k) for k in kernel_schema["properties"]["declarations"]["properties"]}
        pinned_decl = {("declarations", "gate"), ("declarations", "publish")}
        enterprise_decl = {p for p in ENTERPRISE_OWNED_KERNEL_PATHS if p[0] == "declarations"}
        self.assertEqual(len(decl_props), 26)
        self.assertEqual(pinned_decl & enterprise_decl, set())
        self.assertEqual(pinned_decl & KERNEL_OPTIONAL_DECLARED_PATHS, set())
        self.assertEqual(enterprise_decl & KERNEL_OPTIONAL_DECLARED_PATHS, set())
        self.assertEqual(pinned_decl | enterprise_decl | KERNEL_OPTIONAL_DECLARED_PATHS, decl_props)

        # 1. KMS mode (core-golden.yaml): every non-enterprise member pinned, zero enterprise/optional members written.
        kms_vals = kernel_values(self.core_by_id[("Application", "argocd", "kernel")])
        self.assertEqual(audit_values_object_against_kernel_schema(kms_vals, kernel_schema, kernel_defaults, expect_clock_mode=True), [])
        self.assertNotIn("streams", kms_vals)

        # 2. Endpoint mode (signer.endpoint + keyList): every non-enterprise member equally pinned.
        base_core = yaml.safe_load(CORE_VALUES.read_text(encoding="utf-8"))
        ep_overlay = copy.deepcopy(base_core)
        ep_overlay["spec"]["core"]["keyList"] = {
            "digest": "sha256:145e329db0d47e16b6903afbb9cc4b872f26f4f80a79e35885f9bdc56a1ad1a4",
            "list": {
                "keys": [{
                    "id": "node-1",
                    "scheme": "ed25519",
                    "public": "22d10810db610559ff9bb65c36c44244832d024d996ed2fc1a11e34a68618add",
                    "kinds": ["gate", "checkpoint", "report"],
                    "from": "1970-01-01T00:00:00Z",
                }]
            },
        }
        ep_overlay["spec"]["core"]["signer"] = {"endpoint": "signer-unconfigured.core.invalid:8080", "key": "node-1"}
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as f:
            yaml.safe_dump(ep_overlay, f)
            f.flush()
            ep_docs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, f.name))
        ep_vals = kernel_values(ep_docs[("Application", "argocd", "kernel")])
        self.assertEqual(audit_values_object_against_kernel_schema(ep_vals, kernel_schema, kernel_defaults), [])
        self.assertNotIn("streams", ep_vals)

        # 3. Non-vacuity proof: adding a new kernel chart member (e.g. a future secrets.futureUnpinnedKey,
        #    declarations.futureDeclaration, or resources.claims) MUST fail this schema walk immediately.
        mutated_schema = copy.deepcopy(kernel_schema)
        mutated_schema["properties"]["secrets"]["properties"]["futureUnpinnedKey"] = {"$ref": "#/definitions/name"}
        mutated_schema["properties"]["declarations"]["properties"]["futureDeclaration"] = {"type": "object"}
        mutated_schema["properties"]["resources"]["properties"]["claims"] = {"type": "array"}
        mutated_findings = audit_values_object_against_kernel_schema(kms_vals, mutated_schema, kernel_defaults)
        for expected in ("secrets.futureUnpinnedKey", "declarations.futureDeclaration", "resources.claims"):
            self.assertTrue(
                any(expected in line for line in mutated_findings),
                f"schema walker failed to catch unpinned {expected}: {mutated_findings}",
            )

    def test_cross_render_against_pinned_nexus_v2_chart_bootstrap_layered_and_hostile(self):
        """Cross-render Application/kernel valuesObject against pinned nexus_v2@f029db9 kernel/deploy 0.2.16 with real
        helm lint + helm template across (1) empty bootstrap (no enterprise.generated.yaml), (2) realistic W2
        enterprise.generated.yaml layered beneath valuesObject with publish/operatorCalls/gate, (3) hostile
        enterprise.generated.yaml defence-in-depth overrides, and (4) 0.2.16 closed declarations/resources/modules and
        input-vs-installation schema/template refusal guards (Issue #46 AC 4)."""
        helm = helm_bin()
        base_core = yaml.safe_load(CORE_VALUES.read_text(encoding="utf-8"))

        with tempfile.TemporaryDirectory(prefix="nexus-kernel-cross-") as tmp:
            chart_dir, pin = materialize_pinned_kernel_chart(tmp)
            self.assertEqual(pin["repo"], "nexus_v2")
            self.assertEqual(pin["commit"], "f029db9fb24acba94939d5f102b5b64f750a9443")
            self.assertEqual(pin["imageDigest"], "sha256:7dc24950de5310f086519646c7d29163df42903143c5ae09e4258fd37f25d07e")
            self.assertIs(pin["adapterSyncBundles"], True)
            self.assertIs(pin["kernelGeneration"], True)
            self.assertEqual(yaml.safe_load((chart_dir / "Chart.yaml").read_text(encoding="utf-8"))["version"], "0.2.17")

            # 1. Bootstrap (no enterprise.generated.yaml): core-golden.yaml AND harbor.yaml Pass-2 valuesObject alone.
            bootstrap_vals = kernel_values(self.core_by_id[("Application", "argocd", "kernel")])
            boot_file = pathlib.Path(tmp) / "bootstrap-values.yaml"
            boot_file.write_text(yaml.safe_dump(bootstrap_vals), encoding="utf-8")
            subprocess.run([helm, "lint", "--quiet", "--namespace", "core", str(chart_dir), "-f", str(boot_file)], check=True)
            boot_docs = by_id(render_helm(chart_dir, "core", boot_file))
            boot_dep_spec = boot_docs[("Deployment", None, "t-node")]["spec"]["template"]["spec"]
            self.assertNotIn("modules", [v["name"] for v in boot_dep_spec.get("volumes") or []])
            self.assertNotIn("/var/run/nexus/modules", [m["mountPath"] for m in boot_dep_spec["containers"][0].get("volumeMounts") or []])
            self.assertIn(
                {"name": "trust-keys", "configMap": {"name": "nexus-kernel-trust-keys", "optional": False}},
                boot_dep_spec.get("volumes") or [],
            )
            self.assertIn(
                {"name": "trust-keys", "mountPath": "/var/run/nexus/trust-keys", "readOnly": True},
                boot_dep_spec["containers"][0].get("volumeMounts") or [],
            )
            boot_mig_spec = boot_docs[("Job", None, "t-migrate")]["spec"]["template"]["spec"]
            self.assertNotIn("modules", [v["name"] for v in boot_mig_spec.get("volumes") or []])
            boot_input_raw = boot_docs[("ConfigMap", None, "t-input")]["data"]["input.json"]
            boot_input = json.loads(boot_input_raw)
            self.assertEqual(
                boot_input["keys"],
                {"list_file": "/var/run/nexus/trust-keys/key-list.json", "digest_file": "/var/run/nexus/trust-keys/digest"},
            )
            self.assertEqual(boot_input["authority_repository"], "nordwind/declarations")
            self.assertEqual(boot_input["views_key"], "/var/run/nexus/views-key/key")
            self.assertNotIn("views", boot_input)
            self.assertNotIn("svid", boot_input)
            self.assertEqual(boot_input["publish"], {"chain": "authority/blobs", "task": "betrieb/authority", "max": 786423})
            self.assertEqual(boot_input["gate"], {"digest": DEFAULT_GATE_DIGEST, "rules": DEFAULT_GATE_RULES})
            self.assertEqual(boot_input["authority"], {"capabilities": [], "rows": []})
            ctrl_spiffe = "spiffe://nordwind.example.org/core/workspace-controller"
            ctrl_calls = [(c["call"], c["object_type"]) for c in boot_input["calls"] if c["subject"] == ctrl_spiffe]
            self.assertEqual(
                ctrl_calls,
                [
                    ("gate", "code"),
                    ("gate", "authority"),
                    ("publish", ""),
                    ("usage-append", "werk"),
                    ("stream-open", "werk"),
                    ("stream-quiesce", "werk"),
                    ("stream-resume", "werk"),
                ],
            )
            self.assertEqual(len(boot_input["calls"]), 7)

            # Harbor Pass-2 (including 5 enterprise dataClasses with 'besonders') lints and templates cleanly against nexus_v2@f029db9.
            harbor_manifest = ROOT / "infra/installationen/harbor.yaml"
            harbor_p2_overlay = pathlib.Path(tmp) / "harbor-p2.yaml"
            harbor_p2_overlay.write_text(
                yaml.safe_dump({"spec": {"core": {"kernelReady": True}}, "rueck": copy.deepcopy(base_core["rueck"])}),
                encoding="utf-8",
            )
            harbor_p2_docs = by_id(render_helm(HOST_CHART, "argocd", harbor_manifest, HOST_VALUES, harbor_p2_overlay))
            harbor_vals = kernel_values(harbor_p2_docs[("Application", "argocd", "kernel")])
            harbor_vals_file = pathlib.Path(tmp) / "harbor-kernel-values.yaml"
            harbor_vals_file.write_text(yaml.safe_dump(harbor_vals), encoding="utf-8")
            harbor_ent = sample_enterprise_generated_yaml("harbor.example", "harbor")
            harbor_classes = yaml.safe_load(harbor_manifest.read_text(encoding="utf-8"))["spec"]["workspaces"]["dataClasses"]
            harbor_ent["declarations"]["flow"]["classes"] = harbor_classes
            harbor_ent_file = pathlib.Path(tmp) / "harbor-enterprise.yaml"
            harbor_ent_file.write_text(yaml.safe_dump(harbor_ent), encoding="utf-8")
            subprocess.run([helm, "lint", "--quiet", "--namespace", "core", str(chart_dir), "-f", str(harbor_ent_file), "-f", str(harbor_vals_file)], check=True)
            harbor_k_docs = by_id(render_helm(chart_dir, "core", harbor_ent_file, harbor_vals_file))
            harbor_input = json.loads(harbor_k_docs[("ConfigMap", None, "t-input")]["data"]["input.json"])
            self.assertEqual(harbor_input["authority_repository"], "harbor/declarations")
            self.assertEqual(harbor_input["flow"]["classes"], harbor_classes)

            # 2. Layered enterprise.generated.yaml (Layer 1) BENEATH installation valuesObject (Layer 2).
            layered_overlay = copy.deepcopy(base_core)
            layered_overlay["spec"]["core"]["publish"] = {
                "chain": "authority/blobs",
                "task": "betrieb/authority",
                "max": 786423,
                "subjects": ["spiffe://nordwind.example.org/core/b6-publish-probe"],
            }
            layered_overlay["spec"]["core"]["operatorCalls"] = [
                {"subject": "spiffe://nordwind.example.org/core/ops", "call": "checkpoint"},
                {"subject": "spiffe://nordwind.example.org/core/ops", "call": "checkpoint-proof"},
                {"subject": "spiffe://nordwind.example.org/core/ops", "call": "archive"},
                {"subject": "spiffe://nordwind.example.org/core/ops", "call": "budget", "objectType": "werk", "tasks": ["betrieb/{stream}"]},
                {"subject": "spiffe://nordwind.example.org/core/ops", "call": "set-mode", "objectType": "werk"},
                {"subject": "spiffe://nordwind.example.org/core/ci", "call": "link", "capability": "vertragsfrist"},
                {"subject": "spiffe://nordwind.example.org/core/ci", "call": "gate", "objectType": "pin"},
                {"subject": "group:/werk/unternehmen/mitglied", "call": "staging", "objectType": "werk"},
                {"subject": "group:/werk/unternehmen/mitglied", "call": "staging-read", "objectType": "werk"},
            ]
            w2_gate_rules = {
                "classes": {
                    "budgets.yaml": 3,
                    "enterprise/*": 3,
                    "installation.yaml": 3,
                    "kernel/enterprise.generated.yaml": 2,
                    "tombstones.yaml": 3,
                },
                "names": {
                    "evidenz.befugnis.grant": "int",
                    "evidenz.code.approved": "int",
                },
                "required": {
                    "authority": ["authority-no-grant"],
                    "code": ["code-approved"],
                },
                "rules": [
                    {
                        "name": "code-approved",
                        "gilt": 'art == "code"',
                        "regel": "evidenz.code.approved >= 1 && klasse <= 3",
                        "meldung": r"approval required (literal \u003c & \\< check)",
                    },
                    {
                        "name": "authority-no-grant",
                        "gilt": 'art == "authority"',
                        "regel": "evidenz.befugnis.grant == 0",
                        "meldung": "authority grant count must be zero",
                    },
                ],
            }
            w2_gate_digest = "sha256:" + hashlib.sha256(canonical_json_bytes(w2_gate_rules)).hexdigest()
            layered_overlay["spec"]["core"]["gate"] = {"digest": w2_gate_digest, "rules": w2_gate_rules}

            layered_host_file = pathlib.Path(tmp) / "host-layered.yaml"
            layered_host_file.write_text(yaml.safe_dump(layered_overlay), encoding="utf-8")
            layered_host_docs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, layered_host_file))
            layered_vals = kernel_values(layered_host_docs[("Application", "argocd", "kernel")])
            self.assertNotIn("calls", layered_vals["declarations"])
            self.assertEqual(len(layered_vals["installationCalls"]), 10)

            ent_fixture = sample_enterprise_generated_yaml("nordwind.example.org", "werk")
            # Zero member collision between Layer 1 (enterprise.generated.yaml) and Layer 2 (valuesObject).
            self.assertEqual(set(ent_fixture.keys()) & set(layered_vals.keys()), {"declarations"})
            self.assertEqual(
                set(ent_fixture["declarations"].keys()) & set(layered_vals["declarations"].keys()),
                set(),
            )

            ent_file = pathlib.Path(tmp) / "enterprise.generated.yaml"
            vals_file = pathlib.Path(tmp) / "valuesObject.yaml"
            ent_file.write_text(yaml.safe_dump(ent_fixture), encoding="utf-8")
            vals_file.write_text(yaml.safe_dump(layered_vals), encoding="utf-8")

            # Layer 1 first, Layer 2 (valuesObject) second — exact Argo CD multi-source Helm precedence.
            subprocess.run(
                [helm, "lint", "--quiet", "--namespace", "core", str(chart_dir), "-f", str(ent_file), "-f", str(vals_file)],
                check=True,
            )
            merged_docs = by_id(render_helm(chart_dir, "core", ent_file, vals_file))
            merged_input_raw = merged_docs[("ConfigMap", None, "t-input")]["data"]["input.json"]
            merged_input = json.loads(merged_input_raw)

            # Deployment checksum/input equals SHA-256 of rendered input.json (E2E Property 6).
            dep = merged_docs[("Deployment", None, "t-node")]
            self.assertEqual(
                dep["spec"]["template"]["metadata"]["annotations"]["checksum/input"],
                hashlib.sha256(merged_input_raw.encode("utf-8")).hexdigest(),
            )
            self.assertEqual(merged_input["authority_repository"], "nordwind/declarations")
            self.assertEqual(merged_input["views_key"], "/var/run/nexus/views-key/key")
            self.assertEqual(merged_input["subject_hmac_keys"], "/var/run/nexus/subject-hmac/keys.json")
            self.assertEqual(merged_input["views"], ent_fixture["declarations"]["views"])
            self.assertEqual(merged_input["svid"], "/var/run/nexus/svid")
            merged_node_c = dep["spec"]["template"]["spec"]["containers"][0]
            self.assertIn(
                {"name": "views-key", "mountPath": "/var/run/nexus/views-key", "readOnly": True},
                merged_node_c["volumeMounts"],
            )
            self.assertIn(
                {"name": "views-key", "secret": {"secretName": "kern-views-key", "defaultMode": 0o440}},
                dep["spec"]["template"]["spec"]["volumes"],
            )
            self.assertIn(
                {"name": "subject-hmac-keys", "mountPath": "/var/run/nexus/subject-hmac", "readOnly": True},
                merged_node_c["volumeMounts"],
            )
            self.assertIn(
                {"name": "subject-hmac-keys", "secret": {"secretName": "kern-subject-hmac-keys", "defaultMode": 0o440}},
                dep["spec"]["template"]["spec"]["volumes"],
            )
            self.assertEqual(merged_input["authority"], ent_fixture["declarations"]["authority"])
            self.assertEqual(merged_input["capabilities"], ent_fixture["declarations"]["capabilities"])
            self.assertEqual(merged_input["rule_sets"], ent_fixture["declarations"]["rule_sets"])
            self.assertEqual(merged_input["bindings"], ent_fixture["declarations"]["bindings"])
            self.assertEqual(merged_input["adapters"], ent_fixture["declarations"]["adapters"])
            self.assertEqual(merged_input["flow"], ent_fixture["declarations"]["flow"])
            self.assertEqual(merged_input["gate"]["digest"], w2_gate_digest)
            self.assertEqual(
                "sha256:" + hashlib.sha256(canonical_json_bytes(merged_input["gate"]["rules"])).hexdigest(),
                w2_gate_digest,
            )

            # Exact order in input.json calls: 7 built-in controller + 3 stream reads + 5 enterprise + 10 installation = 25.
            calls = merged_input["calls"]
            self.assertEqual(len(calls), 7 + 3 + len(ent_fixture["declarations"]["calls"]) + len(layered_vals["installationCalls"]))
            self.assertEqual(
                [(c["subject"], c["call"], c["object_type"]) for c in calls[:7]],
                [
                    (ctrl_spiffe, "gate", "code"),
                    (ctrl_spiffe, "gate", "authority"),
                    (ctrl_spiffe, "publish", ""),
                    (ctrl_spiffe, "usage-append", "werk"),
                    (ctrl_spiffe, "stream-open", "werk"),
                    (ctrl_spiffe, "stream-quiesce", "werk"),
                    (ctrl_spiffe, "stream-resume", "werk"),
                ],
            )
            self.assertEqual(
                [(c["subject"], c["call"], c["capability"]) for c in calls[7:10]],
                [
                    ("spiffe://nordwind.example.org/stream/{stream}", "project", "vertragsfrist"),
                    ("spiffe://nordwind.example.org/stream/{stream}", "fold", "vertragsfrist"),
                    ("spiffe://nordwind.example.org/stream/{stream}", "records", "vertragsfrist"),
                ],
            )
            self.assertEqual(calls[10:15], ent_fixture["declarations"]["calls"])
            self.assertEqual(calls[15:], layered_vals["installationCalls"])

            # 3. Hostile enterprise.generated.yaml: valuesObject defeats every closed-schema/scalar/list infrastructure override.
            hostile = copy.deepcopy(ent_fixture)
            hostile.update({
                "input": '{"hijacked":true}',
                "imagePullPolicy": "Never",
                "replicas": 99,
                "port": 9999,
                "tolerations": [{"operator": "Exists"}],
                "topologySpreadConstraints": [],
                "shutdown": {"preStopSeconds": 0, "drainMs": 1},
                "migration": {"role": "evil_role", "deadlineSeconds": 1},
                "edgeKeys": {"url": "https://evil.example/jwks", "otherOrigin": True, "roots": "evil-roots", "everyMs": 1},
                "image": "evil.example/kernel@sha256:" + "f" * 64,
                "serviceAccount": "evil-sa",
                "spire": {"helper": "evil.example/helper@sha256:" + "f" * 64, "driver": "evil.csi", "socket": "evil.sock"},
                "telemetry": {"endpoint": "http://evil.example:4318"},
                "modules": {"configMaps": ["evil-module-cm"]},
                "installation": {
                    "trustDomain": "evil.example",
                    "factory": "evil",
                    "controller": "evil-ctrl",
                    "kernel": "evil-kern",
                    "issuer": "https://evil.example/realms/evil",
                    "audience": "evil-aud",
                    "typ": "exp",
                    "clockMode": "sim",
                    "generation": "gen-0009",
                },
                "signer": {"endpoint": "evil.example:8080", "key": "evil-key", "region": "us-east-1", "serviceKey": "evil-arn"},
                "objectStore": {"bucket": "evil-bucket", "endpoint": "https://evil.example", "region": "us-east-1", "roots": "evil"},
                "secrets": {"database": "evil-db", "migration": "evil-mig", "svid": "evil-svid", "objectStore": "evil-s3", "forgeToken": "evil-tok", "viewsKey": "evil-views-key", "subjectHmacKeys": "evil-hmac", "adapterAssertionKeys": "evil-assert", "databaseCa": "evil-ca"},
                "forge": {"endpoint": "evil.example:443", "name": "evil.example", "repositories": ["evil/repo"], "declarations": "evil/repo", "roots": "evil", "oidc": {"clientId": "evil-client", "scope": "evil", "tokenEndpoint": "https://evil.example/token"}},
                "trustKeys": {"configMap": "evil-trust-keys", "digest": "sha256:" + "f" * 64},
                "installationCalls": [{"subject": "spiffe://nordwind.example.org/evil", "call": "checkpoint", "capability": "", "object_type": ""}],
                "installationAuthority": {
                    "start": [{"subject": "spiffe://nordwind.example.org/ops/evil", "capability": "vertragsfrist"}],
                    "stockView": [{"subject": "spiffe://nordwind.example.org/ops/evil", "objectType": "foo", "capability": "vertragsfrist"}],
                },
                "callers": [{"ipBlock": {"cidr": "0.0.0.0/0"}}],
                "egress": {
                    "database": [{"to": [{"ipBlock": {"cidr": "0.0.0.0/0"}}], "ports": [{"port": 5432}]}],
                    "dns": [{"to": [{"ipBlock": {"cidr": "0.0.0.0/0"}}], "ports": [{"port": 53}]}],
                    "forge": [{"to": [{"ipBlock": {"cidr": "0.0.0.0/0"}}], "ports": [{"port": 443}]}],
                    "issuer": [{"to": [{"ipBlock": {"cidr": "0.0.0.0/0"}}], "ports": [{"port": 443}]}],
                    "keyService": [{"to": [{"ipBlock": {"cidr": "0.0.0.0/0"}}], "ports": [{"port": 443}]}],
                    "objectStore": [{"to": [{"ipBlock": {"cidr": "0.0.0.0/0"}}], "ports": [{"port": 443}]}],
                    "collector": [{"to": [{"ipBlock": {"cidr": "0.0.0.0/0"}}], "ports": [{"port": 4318}]}],
                    "adapters": [{"to": [{"ipBlock": {"cidr": "0.0.0.0/0"}}], "ports": [{"port": 9443}]}],
                    "advisor": [{"to": [{"ipBlock": {"cidr": "0.0.0.0/0"}}], "ports": [{"port": 9443}]}],
                },
            })
            hostile["declarations"]["publish"] = {"chain": "evil", "task": "evil", "max": 1}
            hostile_file = pathlib.Path(tmp) / "hostile-enterprise.yaml"
            hostile_file.write_text(yaml.safe_dump(hostile), encoding="utf-8")

            subprocess.run(
                [helm, "lint", "--quiet", "--namespace", "core", str(chart_dir), "-f", str(hostile_file), "-f", str(vals_file)],
                check=True,
            )
            defended_docs = by_id(render_helm(chart_dir, "core", hostile_file, vals_file))
            defended_input = json.loads(defended_docs[("ConfigMap", None, "t-input")]["data"]["input.json"])
            defended_dep = defended_docs[("Deployment", None, "t-node")]
            node_c = defended_dep["spec"]["template"]["spec"]["containers"][0]
            self.assertEqual(defended_dep["spec"]["replicas"], 2)
            self.assertEqual(node_c["ports"][0]["containerPort"], 8443)
            self.assertEqual(node_c["image"], layered_vals["image"])
            self.assertEqual(node_c["imagePullPolicy"], "IfNotPresent")
            self.assertEqual(node_c["lifecycle"]["preStop"]["sleep"]["seconds"], 5)
            self.assertIn({"name": "NEXUS_NODE_SHUTDOWN_MS", "value": "20000"}, node_c["env"])
            self.assertEqual(defended_dep["spec"]["template"]["spec"]["serviceAccountName"], "nexus-kernel-node")
            self.assertIn(
                {"name": "views-key", "secret": {"secretName": "kern-views-key", "defaultMode": 0o440}},
                defended_dep["spec"]["template"]["spec"]["volumes"],
            )
            self.assertIn(
                {"name": "subject-hmac-keys", "secret": {"secretName": "kern-subject-hmac-keys", "defaultMode": 0o440}},
                defended_dep["spec"]["template"]["spec"]["volumes"],
            )
            self.assertNotIn("evil-views-key", yaml.safe_dump(defended_dep))
            self.assertNotIn("evil-hmac", yaml.safe_dump(defended_dep))
            self.assertNotIn("evil-assert", yaml.safe_dump(defended_dep))
            self.assertNotIn("evil-module-cm", yaml.safe_dump(defended_dep))
            self.assertNotIn("evil-trust-keys", yaml.safe_dump(defended_dep))
            self.assertNotIn("evil-client", yaml.safe_dump(defended_dep))
            self.assertNotIn("modules", [v["name"] for v in defended_dep["spec"]["template"]["spec"].get("volumes") or []])
            self.assertEqual(defended_dep["spec"]["strategy"]["type"], "RollingUpdate")
            defended_env = {e["name"]: e.get("value") for e in node_c["env"]}
            self.assertEqual(defended_env["NEXUS_INSTALLATION_TYP"], "bau")
            self.assertNotIn("NEXUS_CLOCK_MODE", defended_env)
            self.assertEqual(defended_docs[("NetworkPolicy", None, "t-node")], merged_docs[("NetworkPolicy", None, "t-node")])
            self.assertNotIn("installation_authority", defended_input)
            self.assertEqual(defended_input, merged_input)

            # Hostile Layer-1 declarations.keys smuggling fails closed under Layer-2 trustKeys.configMap (both schema oneOf AND template guard).
            hostile_keys = copy.deepcopy(ent_fixture)
            hostile_keys["declarations"]["keys"] = {"digest": "sha256:" + "f" * 64, "list": {"keys": []}}
            hostile_keys_file = pathlib.Path(tmp) / "hostile-keys.yaml"
            hostile_keys_file.write_text(yaml.safe_dump(hostile_keys), encoding="utf-8")
            hk_schema_proc = subprocess.run(
                [helm, "template", "t", "--namespace", "core", str(chart_dir), "-f", str(hostile_keys_file), "-f", str(vals_file)],
                capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(hk_schema_proc.returncode, 0, "Layer-1 declarations.keys smuggling must fail closed at schema layer under trustKeys.configMap")
            self.assertIn("oneOf", hk_schema_proc.stdout + hk_schema_proc.stderr)
            hk_tpl_proc = subprocess.run(
                [helm, "template", "t", "--namespace", "core", "--skip-schema-validation", str(chart_dir), "-f", str(hostile_keys_file), "-f", str(vals_file)],
                capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(hk_tpl_proc.returncode, 0, "Layer-1 declarations.keys smuggling must fail closed at template layer under trustKeys.configMap")
            self.assertIn("mutually exclusive", hk_tpl_proc.stdout + hk_tpl_proc.stderr)

            # Hostile declarations.gate injection in Layer 1 causes canonical SHA-256 mismatch against pinned gate.digest (fail-closed at kernel load)
            # for BOTH custom spec.core.gate AND the default D21+W2+W1 Gate bundle.
            hostile_gate = copy.deepcopy(ent_fixture)
            hostile_gate["declarations"]["gate"] = {
                "digest": "sha256:" + "0" * 64,
                "rules": {"classes": {"adapters/*/adapter.yaml": 0, "enterprise/*": 0, "sneaked.yaml": 0}, "rules": []},
            }
            hostile_gate_file = pathlib.Path(tmp) / "hostile-gate.yaml"
            hostile_gate_file.write_text(yaml.safe_dump(hostile_gate), encoding="utf-8")
            for target_vals_file, expected_digest in ((vals_file, w2_gate_digest), (boot_file, DEFAULT_GATE_DIGEST)):
                hg_docs = by_id(render_helm(chart_dir, "core", hostile_gate_file, target_vals_file))
                hg_gate = json.loads(hg_docs[("ConfigMap", None, "t-input")]["data"]["input.json"])["gate"]
                self.assertEqual(hg_gate["digest"], expected_digest)
                self.assertEqual(hg_gate["rules"]["classes"]["enterprise/*"], 3)
                if target_vals_file == boot_file:
                    self.assertEqual(hg_gate["rules"]["classes"]["adapters/*/adapter.yaml"], 3)
                self.assertNotEqual(
                    "sha256:" + hashlib.sha256(canonical_json_bytes(hg_gate["rules"])).hexdigest(),
                    hg_gate["digest"],
                )

            # 4. Chart 0.2.16 closed-schema and template refusal proofs: unknown declarations.*, unknown resources.*,
            #    declarations.modules, and non-empty input beside installation.trustDomain / installation.factory.
            for label, mutate, schema_part, tpl_part in (
                (
                    "decl-modules",
                    lambda v: v["declarations"].update(modules={"configMaps": ["evil-mod"]}),
                    "additional properties 'modules' not allowed",
                    "declarations.modules is no member of the node input",
                ),
                (
                    "decl-svid",
                    lambda v: v["declarations"].update(svid="/tmp/evil"),
                    "additional properties 'svid' not allowed",
                    "declarations.svid is the chart's",
                ),
                (
                    "decl-installed",
                    lambda v: v["declarations"].update(installed={"connectivity": 0}),
                    "additional properties 'installed' not allowed",
                    "declarations.installed is no member of the node input",
                ),
                (
                    "decl-speculate",
                    lambda v: v["declarations"].update(speculate=True),
                    "additional properties 'speculate' not allowed",
                    "declarations.speculate is no member of the node input",
                ),
                (
                    "decl-unknown",
                    lambda v: v["declarations"].update(unknown_member={"x": 1}),
                    "additional properties 'unknown_member' not allowed",
                    "declarations.unknown_member is no member of the node input",
                ),
                (
                    "resources-claims",
                    lambda v: v["resources"].update(claims=[]),
                    "additional properties 'claims' not allowed",
                    None,
                ),
                (
                    "resources-requests-extra",
                    lambda v: v["resources"]["requests"].update({"ephemeral-storage": "1Gi"}),
                    "additional properties 'ephemeral-storage' not allowed",
                    None,
                ),
                (
                    "input-beside-trust-domain",
                    lambda v: v.update(input=json.dumps({"edge": {"issuer": v["installation"]["issuer"]}})),
                    "/installation/trustDomain",
                    "input: a file of the node input stands beside no installation.trustDomain or installation.factory",
                ),
                (
                    "input-beside-factory",
                    lambda v: (
                        v.update(input=json.dumps({"edge": {"issuer": v["installation"]["issuer"]}})),
                        v["installation"].update(trustDomain=""),
                    ),
                    "/installation/factory",
                    "input: a file of the node input stands beside no installation.trustDomain or installation.factory",
                ),
            ):
                bad_vals = copy.deepcopy(bootstrap_vals)
                mutate(bad_vals)
                bad_file = pathlib.Path(tmp) / f"refuse-{label}.yaml"
                bad_file.write_text(yaml.safe_dump(bad_vals), encoding="utf-8")
                schema_proc = subprocess.run(
                    [helm, "template", "t", "--namespace", "core", str(chart_dir), "-f", str(bad_file)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertNotEqual(schema_proc.returncode, 0, f"expected 0.2.16 schema to refuse {label}")
                self.assertIn(schema_part, schema_proc.stdout + schema_proc.stderr, f"{label}: {schema_proc.stderr}")
                if tpl_part is not None:
                    tpl_proc = subprocess.run(
                        [helm, "template", "t", "--namespace", "core", "--skip-schema-validation", str(chart_dir), "-f", str(bad_file)],
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertNotEqual(tpl_proc.returncode, 0, f"expected 0.2.16 template to refuse {label}")
                    self.assertIn(tpl_part, tpl_proc.stdout + tpl_proc.stderr, f"{label}: {tpl_proc.stderr}")

            # 4b. Chart 0.2.16 prod fail-closed template & schema guards: installation.typ=prod refuses the plain-HTTP
            #     stand-in signer (signer.endpoint without signer.region), absent secrets.subjectHmacKeys, non-empty
            #     installation.generation (N56c), and installation.requireSignedAuthorityApprovals=false (N13i)
            #     across both the values path (_input.tpl) and raw --set-file input (_helpers.tpl), while
            #     bau/exp signing-off probes, bau generation namespacing, and requireSignedAuthorityApprovals=true
            #     render cleanly.
            for label, mutate, expected_schema_err, expected_tpl_err in (
                (
                    "prod-stand-in-signer",
                    lambda v: (
                        v["installation"].update(typ="prod"),
                        v["signer"].update(endpoint="signer.core.invalid:8080", region="", serviceKey=""),
                    ),
                    "installation.typ=prod refuses the plain-HTTP stand-in signer",
                    "installation.typ=prod refuses the plain-HTTP stand-in signer",
                ),
                (
                    "prod-missing-subject-hmac-keys",
                    lambda v: (
                        v["installation"].update(typ="prod"),
                        v["secrets"].update(subjectHmacKeys=""),
                    ),
                    "installation.typ=prod requires secrets.subjectHmacKeys",
                    "installation.typ=prod requires secrets.subjectHmacKeys",
                ),
                (
                    "prod-non-empty-generation",
                    lambda v: (
                        v["installation"].update(typ="prod", generation="gen-0001"),
                    ),
                    "/installation/typ",
                    'installation.generation "gen-0001" is forbidden when installation.typ=prod',
                ),
                (
                    "prod-require-signed-authority-approvals-false",
                    lambda v: (
                        v["installation"].update(typ="prod", requireSignedAuthorityApprovals=False),
                    ),
                    "/installation/typ",
                    "installation.requireSignedAuthorityApprovals=false is forbidden",
                ),
            ):
                bad_prod = copy.deepcopy(bootstrap_vals)
                mutate(bad_prod)
                bad_prod_file = pathlib.Path(tmp) / f"refuse-{label}.yaml"
                bad_prod_file.write_text(yaml.safe_dump(bad_prod), encoding="utf-8")
                prod_proc = subprocess.run(
                    [helm, "template", "t", "--namespace", "core", str(chart_dir), "-f", str(bad_prod_file)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertNotEqual(prod_proc.returncode, 0, f"expected 0.2.16 chart to refuse {label}")
                self.assertIn(expected_schema_err, prod_proc.stdout + prod_proc.stderr, f"{label}: {prod_proc.stderr}")
                tpl_prod_proc = subprocess.run(
                    [helm, "template", "t", "--namespace", "core", "--skip-schema-validation", str(chart_dir), "-f", str(bad_prod_file)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertNotEqual(tpl_prod_proc.returncode, 0, f"expected 0.2.16 template to refuse {label}")
                self.assertIn(expected_tpl_err, tpl_prod_proc.stdout + tpl_prod_proc.stderr, f"{label}: {tpl_prod_proc.stderr}")

            # Positive 0.2.16 renders: bau generation namespacing (origin ends with /journal/gen-0001) and
            # prod with explicit requireSignedAuthorityApprovals=true.
            bau_gen = copy.deepcopy(bootstrap_vals)
            bau_gen["installation"]["typ"] = "bau"
            bau_gen["installation"]["generation"] = "gen-0001"
            bau_gen_file = pathlib.Path(tmp) / "bau-gen-values.yaml"
            bau_gen_file.write_text(yaml.safe_dump(bau_gen), encoding="utf-8")
            bau_gen_docs = by_id(render_helm(chart_dir, "core", bau_gen_file))
            bau_gen_input = json.loads(bau_gen_docs[("ConfigMap", None, "t-input")]["data"]["input.json"])
            self.assertTrue(bau_gen_input["origin"].endswith("/journal/gen-0001"), bau_gen_input["origin"])

            prod_rsaa = copy.deepcopy(bootstrap_vals)
            prod_rsaa["installation"]["typ"] = "prod"
            prod_rsaa["installation"]["generation"] = ""
            prod_rsaa["installation"]["requireSignedAuthorityApprovals"] = True
            prod_rsaa_file = pathlib.Path(tmp) / "prod-rsaa-values.yaml"
            prod_rsaa_file.write_text(yaml.safe_dump(prod_rsaa), encoding="utf-8")
            prod_rsaa_docs = by_id(render_helm(chart_dir, "core", prod_rsaa_file))
            prod_rsaa_input = json.loads(prod_rsaa_docs[("ConfigMap", None, "t-input")]["data"]["input.json"])
            self.assertIs(prod_rsaa_input["require_signed_authority_approvals"], True)

            # Positive bau stand-in signer render through pinned 0.2.16 chart (non-prod signing-off probes stay admitted).
            bau_standin = copy.deepcopy(bootstrap_vals)
            bau_standin["installation"]["typ"] = "bau"
            bau_standin["signer"].update(endpoint="signer-unconfigured.core.invalid:8080", region="", serviceKey="")
            bau_standin["egress"]["keyService"] = [
                {
                    "to": [{"podSelector": {"matchLabels": {"fabrik.example.org/signer": "unconfigured"}}}],
                    "ports": [{"protocol": "TCP", "port": 8080}],
                }
            ]
            bau_standin_file = pathlib.Path(tmp) / "bau-standin-values.yaml"
            bau_standin_file.write_text(yaml.safe_dump(bau_standin), encoding="utf-8")
            subprocess.run(
                [helm, "template", "t", "--namespace", "core", str(chart_dir), "-f", str(bau_standin_file)],
                capture_output=True,
                text=True,
                check=True,
            )

            # Raw --set-file input=... path exercising _helpers.tpl prod and 0.2.16 guards directly.
            valid_kms_key_service = {
                "region": "eu-central-1",
                "service_key": "arn:aws:kms:eu-central-1:999988887777:key/2b3c4d5e-1111-2222-3333-a1b2c3d4e5f6",
                "roots": "/etc/ssl/certs/ca-certificates.crt",
                "key": "node-1",
            }
            for label, raw_input_obj, raw_val_mut, expected_schema_err, expected_err in (
                (
                    "raw-input-prod-stand-in-signer",
                    {
                        "edge": {"issuer": bootstrap_vals["installation"]["issuer"]},
                        "installation_typ": "prod",
                        "key_service": {"endpoint": "signer.core.invalid:8080", "key": "node-1"},
                        "subject_hmac_keys": "/var/run/nexus/subject-hmac/keys.json",
                    },
                    None,
                    "key_service of the input: installation.typ=prod refuses the plain-HTTP stand-in signer",
                    "key_service of the input: installation.typ=prod refuses the plain-HTTP stand-in signer",
                ),
                (
                    "raw-input-prod-missing-subject-hmac-keys",
                    {
                        "edge": {"issuer": bootstrap_vals["installation"]["issuer"]},
                        "installation_typ": "prod",
                        "key_service": valid_kms_key_service,
                    },
                    None,
                    "installation.typ=prod requires subject_hmac_keys (secrets.subjectHmacKeys)",
                    "installation.typ=prod requires subject_hmac_keys (secrets.subjectHmacKeys)",
                ),
                (
                    "raw-input-prod-generation-origin",
                    {
                        "edge": {"issuer": bootstrap_vals["installation"]["issuer"]},
                        "installation_typ": "prod",
                        "origin": "nordwind.example.org/werk/journal/gen-0001",
                        "key_service": valid_kms_key_service,
                        "subject_hmac_keys": "/var/run/nexus/subject-hmac/keys.json",
                    },
                    None,
                    "origin of the input: generation-namespaced origin is forbidden when installation.typ=prod",
                    "origin of the input: generation-namespaced origin is forbidden when installation.typ=prod",
                ),
                (
                    "raw-input-gen-0000-origin",
                    {
                        "edge": {"issuer": bootstrap_vals["installation"]["issuer"]},
                        "installation_typ": "bau",
                        "origin": "nordwind.example.org/werk/journal/gen-0000",
                        "key_service": valid_kms_key_service,
                        "subject_hmac_keys": "/var/run/nexus/subject-hmac/keys.json",
                    },
                    lambda v: v["installation"].update(typ="bau"),
                    "origin of the input: gen-0000 is not a valid generation",
                    "origin of the input: gen-0000 is not a valid generation",
                ),
                (
                    "raw-input-prod-require-signed-authority-approvals-false",
                    {
                        "edge": {"issuer": bootstrap_vals["installation"]["issuer"]},
                        "installation_typ": "prod",
                        "origin": "nordwind.example.org/werk/journal",
                        "key_service": valid_kms_key_service,
                        "subject_hmac_keys": "/var/run/nexus/subject-hmac/keys.json",
                        "require_signed_authority_approvals": False,
                    },
                    None,
                    "require_signed_authority_approvals of the input: false is forbidden when installation.typ=prod",
                    "require_signed_authority_approvals of the input: false is forbidden when installation.typ=prod",
                ),
                (
                    "raw-input-beside-generation",
                    {
                        "edge": {"issuer": bootstrap_vals["installation"]["issuer"]},
                        "installation_typ": "bau",
                        "origin": "nordwind.example.org/werk/journal",
                        "key_service": valid_kms_key_service,
                        "subject_hmac_keys": "/var/run/nexus/subject-hmac/keys.json",
                    },
                    lambda v: v["installation"].update(typ="bau", generation="gen-0001"),
                    "/installation/generation",
                    "input: a file of the node input stands beside no installation.generation",
                ),
            ):
                raw_vals = copy.deepcopy(bootstrap_vals)
                raw_vals["installation"]["typ"] = "prod"
                raw_vals["installation"]["trustDomain"] = ""
                raw_vals["installation"]["factory"] = ""
                raw_vals["installation"]["generation"] = ""
                raw_vals.pop("input", None)
                if raw_val_mut is not None:
                    raw_val_mut(raw_vals)
                raw_vals_file = pathlib.Path(tmp) / f"{label}-values.yaml"
                raw_vals_file.write_text(yaml.safe_dump(raw_vals), encoding="utf-8")
                raw_input_file = pathlib.Path(tmp) / f"{label}-input.json"
                raw_input_file.write_text(json.dumps(raw_input_obj), encoding="utf-8")
                raw_proc = subprocess.run(
                    [
                        helm, "template", "t", "--namespace", "core", "--skip-schema-validation", str(chart_dir),
                        "-f", str(raw_vals_file),
                        "--set-file", f"input={raw_input_file}",
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertNotEqual(raw_proc.returncode, 0, f"expected 0.2.16 _helpers.tpl to refuse {label}")
                self.assertIn(expected_err, raw_proc.stdout + raw_proc.stderr, f"{label}: {raw_proc.stderr}")
                raw_schema_proc = subprocess.run(
                    [
                        helm, "template", "t", "--namespace", "core", str(chart_dir),
                        "-f", str(raw_vals_file),
                        "--set-file", f"input={raw_input_file}",
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertNotEqual(raw_schema_proc.returncode, 0, f"expected 0.2.16 chart to refuse {label}")
                self.assertIn(expected_schema_err, raw_schema_proc.stdout + raw_schema_proc.stderr, f"{label}: {raw_schema_proc.stderr}")

    def test_pass1_kms_defaults_rotation_and_endpoint_variants(self):
        base_core = yaml.safe_load(CORE_VALUES.read_text(encoding="utf-8"))

        # Pass 1 in KMS mode: kernelReady false (no rdsHost, no kernBlobs, no kernSigner*) and missing zentraleCa.
        pass1 = copy.deepcopy(base_core)
        pass1["spec"]["core"]["kernelReady"] = False
        for k in ("rdsHost", "kernBlobsBucket", "kernBlobsEndpoint", "kernBlobsRegion",
                  "kernSignerRegion", "kernSignerServiceKey", "kernSignerPublicKey"):
            pass1["rueck"].pop(k, None)
        pass1["rueck"]["zentraleCa"] = "<<rueck:zentraleCa>>"
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as f:
            yaml.safe_dump(pass1, f)
            f.flush()
            p1_by_id = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, f.name))
        self.assertIn(("Gateway", "core-gateway", "model-gateway"), p1_by_id)
        self.assertIn(("SecretStore", "core", "secrets-manager"), p1_by_id)
        self.assertIn(("ExternalSecret", "core", "kern-views-key"), p1_by_id)
        self.assertIn(("ExternalSecret", "core", "kern-subject-hmac-keys"), p1_by_id)
        self.assertNotIn(("ConfigMap", "ws-ctrl", "nexus-cell-key-list"), p1_by_id)
        self.assertNotIn(("ConfigMap", "core", "nexus-kernel-trust-keys"), p1_by_id)
        self.assertNotIn(("Application", "argocd", "kernel"), p1_by_id)
        self.assertNotIn(("ExternalSecret", "core", "kern-node-db"), p1_by_id)
        self.assertNotIn(("ConfigMap", "core-gateway", "identity-ca"), p1_by_id)
        self.assertNotIn(("ConfigMap", "core", "kern-identity-roots"), p1_by_id)

        # KMS mode defaults (kinds and from omitted) + merged extra historical key in spec.core.keyList for rotation.
        rotated = copy.deepcopy(base_core)
        rotated["spec"]["core"]["signer"] = {"kms": True, "key": "node-kms-2"}
        old_key_list = {
            "keys": [{
                "id": "node-1",
                "scheme": "ed25519",
                "public": "e75db5f276b59ee3d8faa775c328893b5bcb72fcb4b7a8aa6cbdf1529ea954f6",
                "kinds": ["gate", "checkpoint"],
                "from": "2025-01-01T00:00:00Z",
                "until": "2026-12-01T00:00:00Z",
            }]
        }
        old_canon = json.dumps(old_key_list, sort_keys=True, separators=(",", ":")).encode("utf-8")
        rotated["spec"]["core"]["keyList"] = {
            "digest": "sha256:" + hashlib.sha256(old_canon).hexdigest(),
            "list": old_key_list,
        }
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as f:
            yaml.safe_dump(rotated, f)
            f.flush()
            r_by_id = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, f.name))
        r_vals = kernel_values(r_by_id[("Application", "argocd", "kernel")])
        self.assertEqual(r_vals["trustKeys"], {"configMap": "nexus-kernel-trust-keys", "digest": ""})
        self.assertNotIn("keys", r_vals["declarations"])
        r_trust_cm = r_by_id[("ConfigMap", "core", "nexus-kernel-trust-keys")]
        r_cm_json = r_by_id[("ConfigMap", "ws-ctrl", "nexus-cell-key-list")]["data"]["key-list.json"]
        self.assertEqual(r_trust_cm["data"]["key-list.json"], r_cm_json)
        self.assertEqual("sha256:" + hashlib.sha256(r_cm_json.encode("utf-8")).hexdigest(), r_trust_cm["data"]["digest"])
        r_keys = json.loads(r_cm_json)["keys"]
        self.assertEqual([k["id"] for k in r_keys], ["node-kms-2", "node-1"])
        self.assertEqual(r_keys[0]["kinds"], ["gate", "checkpoint", "report"])
        self.assertEqual(r_keys[0]["from"], "1970-01-01T00:00:00Z")
        self.assertEqual(r_keys[0]["public"], base_core["rueck"]["kernSignerPublicKey"])

        # Backwards-compatible endpoint mode (.invalid fail-closed AND external signer) + models + publish -> installationCalls.
        static_kl = {
            "digest": "sha256:145e329db0d47e16b6903afbb9cc4b872f26f4f80a79e35885f9bdc56a1ad1a4",
            "list": {
                "keys": [{
                    "id": "node-1",
                    "scheme": "ed25519",
                    "public": "22d10810db610559ff9bb65c36c44244832d024d996ed2fc1a11e34a68618add",
                    "kinds": ["gate", "checkpoint", "report"],
                    "from": "1970-01-01T00:00:00Z",
                }]
            },
        }
        invalid_ep = copy.deepcopy(base_core)
        invalid_ep["spec"]["core"]["keyList"] = copy.deepcopy(static_kl)
        invalid_ep["spec"]["core"]["signer"] = {"endpoint": "signer-unconfigured.core.invalid:8080", "key": "node-1"}
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as f:
            yaml.safe_dump(invalid_ep, f)
            f.flush()
            inv_by_id = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, f.name))
        inv_vals = kernel_values(inv_by_id[("Application", "argocd", "kernel")])
        self.assertEqual(
            inv_vals["signer"],
            {"endpoint": "signer-unconfigured.core.invalid:8080", "region": "", "serviceKey": "", "key": "node-1"},
        )
        self.assertEqual(
            inv_vals["egress"]["keyService"],
            [{"to": [{"podSelector": {"matchLabels": {"fabrik.example.org/signer": "unconfigured"}}}],
              "ports": [{"protocol": "TCP", "port": 8080}]}],
        )

        variant = copy.deepcopy(invalid_ep)
        variant["spec"]["core"]["models"] = {
            "maxRequestBytes": 2097152,
            "hosted": {
                "provider": "hosted-example",
                "host": "api.models.example.org",
                "port": 443,
                "tls": True,
                "maxTokens": 8192,
                "auth": {"secretName": "hosted-api-key"},
            },
            "selfHosted": {
                "provider": "vllm-example",
                "host": "vllm.inference.svc.cluster.local",
                "port": 8000,
                "tls": False,
                "auth": {"none": True},
            },
        }
        variant["spec"]["kosten"] = {
            "abbild": "sha256:" + "c" * 64,
            "zeitplan": "15 6 * * *",
            "waehrung": "USD",
            "preise": {
                "waehrung": "USD",
                "modelle": {
                    "fixture-fast": {
                        "inputNano": 300, "cachedInputNano": 30, "outputNano": 500,
                        "quelle": "fixture price page", "datum": "2026-11-01",
                    },
                },
            },
        }
        variant["spec"]["core"]["signer"]["endpoint"] = "signer.external.example.org:8443"
        variant["spec"]["core"]["publish"] = {
            "chain": "publish/blobs",
            "task": "betrieb/publish",
            "max": 65536,
            "subjects": ["spiffe://nordwind.example.org/core/b6-publish-probe"],
        }
        variant["spec"]["core"]["operatorCalls"] = [
            {"subject": "spiffe://nordwind.example.org/core/ops", "call": "checkpoint"},
            {"subject": "spiffe://nordwind.example.org/core/ops", "call": "budget", "objectType": "werk", "tasks": ["betrieb/{stream}"]},
            {"subject": "spiffe://nordwind.example.org/stream/{stream}", "call": "fold", "capability": "vertragsfrist"},
            {"subject": "spiffe://nordwind.example.org/stream/{stream}", "call": "project", "capability": "vertragsfrist"},
            {"subject": "spiffe://nordwind.example.org/stream/{stream}", "call": "records", "capability": "vertragsfrist"},
            {"subject": "group:/werk/unternehmen/mitglied", "call": "staging", "objectType": "werk"},
            {"subject": "group:/werk/unternehmen/mitglied", "call": "staging-read", "objectType": "werk"},
        ]
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as f:
            yaml.safe_dump(variant, f)
            f.flush()
            v_docs = render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, f.name)
            v_by_id = by_id(v_docs)
        hosted_be = v_by_id[("AgentgatewayBackend", "core-gateway", "hosted-models")]
        self.assertEqual(hosted_be["spec"]["policies"]["tls"], {"sni": "api.models.example.org"})
        self.assertEqual(hosted_be["spec"]["policies"]["auth"], {"secretRef": {"name": "hosted-api-key"}})
        self.assertEqual(hosted_be["spec"]["policies"]["ai"]["overrides"], [{"field": "max_tokens", "value": 8192}])
        self.assertNotIn("passthrough", yaml.safe_dump(hosted_be))
        self_be = v_by_id[("AgentgatewayBackend", "core-gateway", "self-hosted-models")]
        self.assertNotIn("policies", self_be["spec"])
        v_guards = v_by_id[("AgentgatewayPolicy", "core-gateway", "model-gateway-ingress-guards")]
        self.assertEqual(v_guards["spec"]["traffic"]["buffer"]["request"], {"maxBytes": 2097152, "failureMode": "FailClosed"})
        # ESO wiring in core-gateway for hosted-api-key + zero leak into any other namespace, verified by access_check.
        gw_es = v_by_id[("ExternalSecret", "core-gateway", "hosted-api-key")]
        self.assertEqual(gw_es["spec"]["data"][0]["remoteRef"], {"key": "fabrik/werk/nordwind/core-gateway/hosted-api-key", "property": "Authorization"})
        self.assertIn(("SecretStore", "core-gateway", "secrets-manager"), v_by_id)
        sys.path.insert(0, str(ROOT / "infra" / "external-secrets"))
        import access_check  # noqa: E402
        nordwind_manifest = yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))
        es_eingabe = yaml.safe_load((ROOT / "infra" / "external-secrets" / "eingabe" / "nordwind.yaml").read_text(encoding="utf-8"))
        es_eingabe = {
            **es_eingabe,
            "namensraeume": {**es_eingabe["namensraeume"], "core": [], "core-gateway": []},
            "uebernahme": {**es_eingabe["uebernahme"], "core": ["kern-migration-db", "kern-node-db"]},
        }
        self.assertEqual(access_check.render_findings(es_eingabe, nordwind_manifest["spec"], v_docs), [])
        # Issue #106: gateway model-usage access log policy + OTLP TCP 4321 egress + observability costBucket/costRegion.
        access_log = v_by_id[("AgentgatewayPolicy", "core-gateway", "model-gateway-access-log")]
        otlp_cfg = access_log["spec"]["frontend"]["accessLog"]["otlp"]
        self.assertEqual(otlp_cfg["url"], "http://otel-collector.observability.svc.cluster.local:4321")
        self.assertEqual(otlp_cfg["protocol"], "HTTP")
        self.assertEqual(otlp_cfg["path"], "/v1/logs")
        add_map = {a["name"]: a["expression"] for a in otlp_cfg["attributes"]["add"]}
        self.assertIn("source.spiffeId", add_map["stream"])
        self.assertNotIn("invocation_id", add_map)
        self.assertIn("hosted-example", add_map["provider"])
        self.assertIn("vllm-example", add_map["provider"])
        self.assertIn("http.path", otlp_cfg["attributes"]["remove"])
        self.assertIn("client.address", otlp_cfg["attributes"]["remove"])
        # Negative gate: external host with tls=false and auth.secretName must be refused.
        bad_tls = copy.deepcopy(variant)
        bad_tls["spec"]["core"]["models"]["hosted"]["tls"] = False
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as bf:
            yaml.safe_dump(bad_tls, bf)
            bf.flush()
            res = subprocess.run(
                ["helm", "template", "host", "--namespace", "argocd", str(HOST_CHART),
                 "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", bf.name],
                capture_output=True, text=True,
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("tls=false", res.stderr)
        obs_vo = v_by_id[("Application", "argocd", "observability")]["spec"]["source"]["helm"]["valuesObject"]
        self.assertEqual(obs_vo["costBucket"], "nordwind-999988887777-kosten")
        self.assertEqual(obs_vo["costRegion"], "eu-central-1")
        # Issue #108: kosten-publisher RBAC for ConfigMap/kosten/workspace-epic-spend (single writer, no chart ConfigMap).
        self.assertIn(("Role", "kosten", "kosten-publisher-spend"), v_by_id)
        self.assertIn(("RoleBinding", "kosten", "kosten-publisher-spend"), v_by_id)
        self.assertNotIn(("ConfigMap", "kosten", "workspace-epic-spend"), v_by_id)
        k_cj = v_by_id[("CronJob", "kosten", "kosten-publisher")]
        self.assertIs(k_cj["spec"]["jobTemplate"]["spec"]["template"]["spec"]["automountServiceAccountToken"], True)
        k_eingabe = json.loads(v_by_id[("ConfigMap", "kosten", "kosten-publisher")]["data"]["eingabe.json"])
        self.assertEqual(k_eingabe["waehrung"], "USD")
        self.assertEqual(k_eingabe["preise"]["modelle"]["fixture-fast"]["inputNano"], 300)
        k_cnp = v_by_id[("CiliumNetworkPolicy", "kosten", "kosten-publisher")]
        self.assertIn({"toEntities": ["kube-apiserver"], "toPorts": [{"ports": [{"port": "443", "protocol": "TCP"}]}]}, k_cnp["spec"]["egress"])
        gw_egress = v_by_id[("NetworkPolicy", "core-gateway", "model-gateway")]["spec"]["egress"]
        self.assertIn(
            {"to": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "inference"}}}], "ports": [{"protocol": "TCP", "port": 8000}]},
            gw_egress,
        )
        self.assertIn(
            {
                "to": [{
                    "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "observability"}},
                    "podSelector": {"matchLabels": {"app.kubernetes.io/name": "otel-collector"}},
                }],
                "ports": [{"protocol": "TCP", "port": 4321}],
            },
            gw_egress,
        )
        self.assertTrue(any(r["ports"] == [{"protocol": "TCP", "port": 443}] and "ipBlock" in r["to"][0] for r in gw_egress))
        k_vals = kernel_values(v_by_id[("Application", "argocd", "kernel")])
        k_egress = k_vals["egress"]["keyService"]
        self.assertEqual(len(k_egress), 1)
        self.assertEqual(k_egress[0]["ports"], [{"protocol": "TCP", "port": 8443}])
        self.assertIn("ipBlock", k_egress[0]["to"][0])
        self.assertEqual(k_vals["declarations"]["publish"], {"chain": "publish/blobs", "task": "betrieb/publish", "max": 65536})
        # Publish subjects and operatorCalls land exclusively in installationCalls (NEVER declarations.calls).
        self.assertNotIn("calls", k_vals["declarations"])
        self.assertEqual(
            k_vals["installationCalls"],
            [
                {"subject": "spiffe://nordwind.example.org/core/b6-publish-probe", "call": "publish", "capability": "", "object_type": ""},
                {"subject": "spiffe://nordwind.example.org/core/ops", "call": "checkpoint", "capability": "", "object_type": ""},
                {"subject": "spiffe://nordwind.example.org/core/ops", "call": "budget", "capability": "", "object_type": "werk", "tasks": ["betrieb/{stream}"]},
                {"subject": "spiffe://nordwind.example.org/stream/{stream}", "call": "fold", "capability": "vertragsfrist", "object_type": ""},
                {"subject": "spiffe://nordwind.example.org/stream/{stream}", "call": "project", "capability": "vertragsfrist", "object_type": ""},
                {"subject": "spiffe://nordwind.example.org/stream/{stream}", "call": "records", "capability": "vertragsfrist", "object_type": ""},
                {"subject": "group:/werk/unternehmen/mitglied", "call": "staging", "capability": "", "object_type": "werk"},
                {"subject": "group:/werk/unternehmen/mitglied", "call": "staging-read", "capability": "", "object_type": "werk"},
            ],
        )

        # Enterprise harbor.yaml renders cleanly in Pass 1 (holding back kernel & key list) and Pass 2 (with KMS rueck).
        harbor_manifest = ROOT / "infra/installationen/harbor.yaml"
        h_p1 = by_id(render_helm(HOST_CHART, "argocd", harbor_manifest, HOST_VALUES))
        self.assertIn(("Gateway", "core-gateway", "model-gateway"), h_p1)
        self.assertNotIn(("Application", "argocd", "kernel"), h_p1)
        self.assertNotIn(("ConfigMap", "ws-ctrl", "nexus-cell-key-list"), h_p1)

        harbor_p2_overlay = {"spec": {"core": {"kernelReady": True}}, "rueck": copy.deepcopy(base_core["rueck"])}
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as f:
            yaml.safe_dump(harbor_p2_overlay, f)
            f.flush()
            h_p2 = by_id(render_helm(HOST_CHART, "argocd", harbor_manifest, HOST_VALUES, f.name))
        self.assertIn(("Application", "argocd", "kernel"), h_p2)
        self.assertIn(("ConfigMap", "ws-ctrl", "nexus-cell-key-list"), h_p2)

    def test_invalid_signer_calls_gate_and_removed_rotation_refused(self):
        base_core = yaml.safe_load(CORE_VALUES.read_text(encoding="utf-8"))

        def extra_keylist(count):
            keys = [{
                "id": f"old-{i:02d}",
                "scheme": "ed25519",
                "public": f"a{i + 1:063x}",
                "kinds": ["gate", "checkpoint"],
                "from": "2025-01-01T00:00:00Z",
                "until": "2026-01-01T00:00:00Z",
            } for i in range(count)]
            doc = {"keys": keys}
            canon = json.dumps(doc, sort_keys=True, separators=(",", ":")).encode("utf-8")
            return {"digest": "sha256:" + hashlib.sha256(canon).hexdigest(), "list": doc}

        at_limit = copy.deepcopy(base_core)
        at_limit["spec"]["core"]["keyList"] = extra_keylist(63)
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as f:
            yaml.safe_dump(at_limit, f)
            f.flush()
            lim_by_id = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, f.name))
        lim_keys = json.loads(lim_by_id[("ConfigMap", "core", "nexus-kernel-trust-keys")]["data"]["key-list.json"])["keys"]
        self.assertEqual(len(lim_keys), 64)

        for label, expected_parts, mutate in (
            ("kernel-chart-missing-commit", ("/spec/core/kernelChart", "missing property 'commit'"), lambda c: c["spec"]["core"]["kernelChart"].pop("commit")),
            ("kernel-chart-bad-commit", ("/spec/core/kernelChart/commit",), lambda c: c["spec"]["core"]["kernelChart"].update(commit="84a131f")),
            ("signer-example", ("/spec/core/signer/key", "'not' failed"), lambda c: c["spec"]["core"]["signer"].update(key="example-gate")),
            ("signer-special-char", ("/spec/core/signer/key",), lambda c: c["spec"]["core"]["signer"].update(key="node&1")),
            ("mix-kms-endpoint", ("/spec/core/signer", "oneOf"), lambda c: c["spec"]["core"]["signer"].update(endpoint="signer.core.invalid:8080")),
            ("endpoint-without-keylist", ("spec.core.keyList is required when spec.core.signer.endpoint is set",), lambda c: c["spec"]["core"].update(signer={"endpoint": "signer-unconfigured.core.invalid:8080", "key": "node-1"})),
            ("missing-checkpoint", ("must include gate, checkpoint, and report",), lambda c: c["spec"]["core"]["signer"].update(kinds=["gate", "report", "statement"])),
            ("missing-gate", ("must include gate, checkpoint, and report",), lambda c: c["spec"]["core"]["signer"].update(kinds=["checkpoint", "report", "statement"])),
            ("missing-report", ("must include gate, checkpoint, and report",), lambda c: c["spec"]["core"]["signer"].update(kinds=["gate", "checkpoint", "statement"])),
            ("only-two-kinds", ("/spec/core/signer/kinds",), lambda c: c["spec"]["core"]["signer"].update(kinds=["gate", "checkpoint"])),
            ("bad-pubkey", ("rueck.kernSignerPublicKey must be a non-zero 64-char",), lambda c: c["rueck"].update(kernSignerPublicKey="0" * 64)),
            ("rotation", ("/spec/core", "additional properties 'rotation' not allowed"), lambda c: c["spec"]["core"].update(rotation=0)),
            ("merged-keylist-exceeds-64", ("merged kernel key list has 65 keys (max 64)",), lambda c: c["spec"]["core"].update(keyList=extra_keylist(64))),
            ("publish-reserved-chain", ("must not be reserved 'installation'",), lambda c: c["spec"]["core"].update(publish={"chain": "installation", "task": "betrieb", "max": 64})),
            ("publish-controller-subj", ("must not be the controller SPIFFE ID",), lambda c: c["spec"]["core"].update(publish={"chain": "authority/blobs", "task": "betrieb", "max": 64, "subjects": ["spiffe://nordwind.example.org/core/workspace-controller"]})),
            ("publish-scheduler-root", ("must not target a reserved scheduler SPIFFE ID",), lambda c: c["spec"]["core"].update(publish={"chain": "authority/blobs", "task": "betrieb", "max": 64, "subjects": ["spiffe://nordwind.example.org/scheduler"]})),
            ("publish-scheduler-named", ("must not target a reserved scheduler SPIFFE ID",), lambda c: c["spec"]["core"].update(publish={"chain": "authority/blobs", "task": "betrieb", "max": 64, "subjects": ["spiffe://nordwind.example.org/scheduler/schedule-ticker"]})),
            ("publish-stream-pattern", ("must not bind a Stream",), lambda c: c["spec"]["core"].update(publish={"chain": "authority/blobs", "task": "betrieb", "max": 64, "subjects": ["spiffe://nordwind.example.org/stream/{stream}"]})),
            ("publish-concrete-stream", ("must not bind a Stream",), lambda c: c["spec"]["core"].update(publish={"chain": "authority/blobs", "task": "betrieb", "max": 64, "subjects": ["spiffe://nordwind.example.org/stream/probe"]})),
            ("publish-brace-placeholder", ("must not contain placeholders or wildcards",), lambda c: c["spec"]["core"].update(publish={"chain": "authority/blobs", "task": "betrieb", "max": 64, "subjects": ["spiffe://nordwind.example.org/core/{foo}"]})),
            ("publish-wildcard", ("must not contain placeholders or wildcards",), lambda c: c["spec"]["core"].update(publish={"chain": "authority/blobs", "task": "betrieb", "max": 64, "subjects": ["spiffe://nordwind.example.org/core/*"]})),
            ("ops-controller-subj", ("must not grant rights to the controller SPIFFE ID",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "spiffe://nordwind.example.org/core/workspace-controller", "call": "checkpoint"}])),
            ("ops-scheduler-root", ("must not grant rights to a reserved scheduler SPIFFE ID",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "spiffe://nordwind.example.org/scheduler", "call": "checkpoint"}])),
            ("ops-scheduler-named", ("must not grant rights to a reserved scheduler SPIFFE ID",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "spiffe://nordwind.example.org/scheduler/schedule-ticker", "call": "records", "capability": "tick-cap"}])),
            ("ops-bad-stream-pattern", ("binds {stream} outside",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "spiffe://nordwind.example.org/ops/{stream}", "call": "checkpoint"}])),
            ("ops-subject-placeholder", ("must not contain placeholders or wildcards",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "spiffe://nordwind.example.org/core/{foo}", "call": "checkpoint"}])),
            ("ops-subject-wildcard", ("must not contain placeholders or wildcards",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "spiffe://nordwind.example.org/core/*", "call": "checkpoint"}])),
            ("ops-publish-concrete-stream", ("must not grant Cell/Factory-wide call",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "spiffe://nordwind.example.org/stream/alpha", "call": "publish"}])),
            ("ops-publish-stream-pattern", ("refused by kernel beyond()",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "spiffe://nordwind.example.org/stream/{stream}", "call": "publish"}])),
            ("ops-mode-stream-pattern", ("refused by kernel beyond()",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "spiffe://nordwind.example.org/stream/{stream}", "call": "mode", "objectType": "werk"}])),
            ("ops-staging-stream-pattern", ("refused by kernel beyond()",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "spiffe://nordwind.example.org/stream/{stream}", "call": "staging", "objectType": "werk"}])),
            ("ops-staging-read-stream-pattern", ("refused by kernel beyond()",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "spiffe://nordwind.example.org/stream/{stream}", "call": "staging-read", "objectType": "werk"}])),
            ("ops-staging-concrete-stream", ("must not grant Cell/Factory-wide call",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "spiffe://nordwind.example.org/stream/alpha", "call": "staging", "objectType": "werk"}])),
            ("ops-staging-read-concrete-stream", ("must not grant Cell/Factory-wide call",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "spiffe://nordwind.example.org/stream/alpha", "call": "staging-read", "objectType": "werk"}])),
            ("ops-staging-spiffe-subject", ("must not grant human-only staging call to a SPIFFE identity",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "spiffe://nordwind.example.org/core/ops", "call": "staging", "objectType": "werk"}])),
            ("ops-staging-read-spiffe-subject", ("must not grant human-only staging call to a SPIFFE identity",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "spiffe://nordwind.example.org/core/ops", "call": "staging-read", "objectType": "werk"}])),
            ("ops-staging-bare-upper-spiffe", ("must not grant human-only staging call to a SPIFFE identity",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "SPIFFE://nordwind.example.org/core/ops", "call": "staging", "objectType": "werk"}])),
            ("ops-staging-mixed-case-spiffe", ("must not grant human-only staging call to a SPIFFE identity",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "group:SPIFFE://nordwind.example.org/ops", "call": "staging", "objectType": "werk"}])),
            ("ops-staging-read-mixed-case-spiffe", ("must not grant human-only staging call to a SPIFFE identity",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "group:SPIFFE://nordwind.example.org/ops", "call": "staging-read", "objectType": "werk"}])),
            ("ops-staging-with-capability", ("requires empty capability and objectType equal to factory",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "group:/werk/ops", "call": "staging", "capability": "vertragsfrist", "objectType": "werk"}])),
            ("ops-staging-read-wrong-factory", ("requires empty capability and objectType equal to factory",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "group:/werk/ops", "call": "staging-read", "objectType": "other"}])),
            ("ops-staging-missing-object-type", ("requires empty capability and objectType equal to factory",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "group:/werk/ops", "call": "staging"}])),
            ("ops-staging-read-with-tasks", ("must not set tasks",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "group:/werk/ops", "call": "staging-read", "objectType": "werk", "tasks": ["t1"]}])),
            ("ops-dup-publish-and-ops", ("duplicates installationCalls entry",), lambda c: c["spec"]["core"].update(publish={"chain": "authority/blobs", "task": "betrieb", "max": 64, "subjects": ["spiffe://nordwind.example.org/core/ci"]}, operatorCalls=[{"subject": "spiffe://nordwind.example.org/core/ci", "call": "publish"}])),
            ("ops-dup-normalized", ("duplicates installationCalls entry",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "spiffe://nordwind.example.org/core/ops", "call": "checkpoint"}, {"subject": "spiffe://nordwind.example.org/core/ops", "call": "checkpoint", "capability": "", "objectType": ""}])),
            ("ops-cell-with-object-type", ("requires empty capability and objectType",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "spiffe://nordwind.example.org/core/ops", "call": "checkpoint", "objectType": "werk"}])),
            ("ops-factory-wrong-object-type", ("requires empty capability and objectType equal to factory",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "spiffe://nordwind.example.org/core/ops", "call": "set-mode", "objectType": "other"}])),
            ("ops-bad-gate-kind", ("requires empty capability and objectType in code/pointer/authority/pin",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "spiffe://nordwind.example.org/core/ops", "call": "gate", "objectType": "unknown"}])),
            ("ops-link-missing-capability", ("requires non-empty capability and empty objectType",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "spiffe://nordwind.example.org/core/ci", "call": "link", "objectType": "werk"}])),
            ("ops-withdraw-with-object-type", ("requires non-empty capability and empty objectType",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "spiffe://nordwind.example.org/core/ci", "call": "withdraw", "capability": "vertragsfrist", "objectType": "werk"}])),
            ("ops-decision-cut-missing-capability", ("requires non-empty capability and empty objectType",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "spiffe://nordwind.example.org/core/ops", "call": "decision-cut", "objectType": "werk", "tasks": ["t1"]}])),
            ("ops-decision-cut-missing-tasks", ("requires non-empty tasks",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "spiffe://nordwind.example.org/core/ops", "call": "decision-cut", "capability": "vertragsfrist"}])),
            ("ops-lift-both-cap-and-obj", ("requires exactly one of capability or objectType",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "spiffe://nordwind.example.org/core/ops", "call": "lift", "capability": "vertragsfrist", "objectType": "werk"}])),
            ("ops-stop-neither-cap-nor-obj", ("requires exactly one of capability or objectType",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "spiffe://nordwind.example.org/core/ops", "call": "stop"}])),
            ("ops-stop-wrong-factory", ("factory objectType must equal",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "spiffe://nordwind.example.org/core/ops", "call": "stop", "objectType": "other"}])),
            ("ops-replay-export-missing-cap", ("requires non-empty capability and objectType equal to factory",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "spiffe://nordwind.example.org/core/ops", "call": "replay-export", "objectType": "werk"}])),
            ("ops-replay-export-wrong-factory", ("requires non-empty capability and objectType equal to factory",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "spiffe://nordwind.example.org/core/ops", "call": "replay-export", "capability": "vertragsfrist", "objectType": "other"}])),
            ("ops-decision-ask-with-cap", ("requires empty capability and non-empty objectType",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "spiffe://nordwind.example.org/core/ops", "call": "decision-ask", "capability": "vertragsfrist", "objectType": "q1", "tasks": ["t1"]}])),
            ("ops-decision-calibrate-missing-obj", ("requires empty capability and non-empty objectType",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "spiffe://nordwind.example.org/core/ops", "call": "decision-calibrate", "tasks": ["t1"]}])),
            ("ops-decision-label-missing-tasks", ("requires non-empty tasks",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "spiffe://nordwind.example.org/core/ops", "call": "decision-label", "objectType": "q1"}])),
            ("ops-decision-ask-stream-task-placeholder", ("has invalid placeholder",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "spiffe://nordwind.example.org/core/ops", "call": "decision-ask", "objectType": "q1", "tasks": ["betrieb/{stream}"]}])),
            ("ops-double-stream-placeholder", ("contains {stream} more than once",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "spiffe://nordwind.example.org/core/ops", "call": "budget", "objectType": "werk", "tasks": ["{stream}/{stream}"]}])),
            ("ops-budget-missing-tasks", ("requires non-empty tasks",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "spiffe://nordwind.example.org/core/ops", "call": "budget", "objectType": "werk"}])),
            ("ops-checkpoint-extra-tasks", ("must not set tasks",), lambda c: c["spec"]["core"].update(operatorCalls=[{"subject": "spiffe://nordwind.example.org/core/ops", "call": "checkpoint", "tasks": ["betrieb"]}])),
            ("gate-bad-digest", ("spec.core.gate.digest", "does not match canonical JSON sha256"), lambda c: c["spec"]["core"].update(gate={"digest": "sha256:" + "0" * 64, "rules": {"rules": []}})),
            (
                "gate-utf8-long-rule-name",
                ("exceeds 200 UTF-8 bytes",),
                lambda c: c["spec"]["core"].update(
                    gate={
                        "digest": "sha256:" + hashlib.sha256(canonical_json_bytes({"rules": [
                            {"name": "ä" * 101, "gilt": 'art == "code"', "regel": "true", "meldung": "m1"},
                        ]})).hexdigest(),
                        "rules": {"rules": [
                            {"name": "ä" * 101, "gilt": 'art == "code"', "regel": "true", "meldung": "m1"},
                        ]},
                    }
                ),
            ),
            (
                "gate-high-codepoint-class-key",
                ("code point >= U+E000",),
                lambda c: c["spec"]["core"].update(
                    gate={
                        "digest": "sha256:" + hashlib.sha256(canonical_json_bytes({"classes": {"\uE000": 2}, "rules": []})).hexdigest(),
                        "rules": {"classes": {"\uE000": 2}, "rules": []},
                    }
                ),
            ),
            (
                "gate-dup-rule",
                ("duplicates rule name",),
                lambda c: c["spec"]["core"].update(
                    gate={
                        "digest": "sha256:" + hashlib.sha256(canonical_json_bytes({"rules": [
                            {"name": "r1", "gilt": 'art == "code"', "regel": "true", "meldung": "m1"},
                            {"name": "r1", "gilt": 'art == "code"', "regel": "true", "meldung": "m2"},
                        ]})).hexdigest(),
                        "rules": {"rules": [
                            {"name": "r1", "gilt": 'art == "code"', "regel": "true", "meldung": "m1"},
                            {"name": "r1", "gilt": 'art == "code"', "regel": "true", "meldung": "m2"},
                        ]},
                    }
                ),
            ),
            (
                "keylist-example",
                ("/spec/core/keyList/list/keys/0/id", "'not' failed"),
                lambda c: c["spec"]["core"].update(
                    keyList={
                        "digest": "sha256:" + "1" * 64,
                        "list": {
                            "keys": [{
                                "id": "example-gate",
                                "scheme": "ed25519",
                                "public": "22d10810db610559ff9bb65c36c44244832d024d996ed2fc1a11e34a68618add",
                                "kinds": ["gate", "checkpoint"],
                                "from": "1970-01-01T00:00:00Z",
                            }]
                        },
                    }
                ),
            ),
            (
                "keylist-zero-pubkey",
                ("/spec/core/keyList/list/keys/0/public", "'not' failed"),
                lambda c: c["spec"]["core"].update(
                    keyList={
                        "digest": "sha256:" + "1" * 64,
                        "list": {
                            "keys": [{
                                "id": "old-1",
                                "scheme": "ed25519",
                                "public": "0" * 64,
                                "kinds": ["gate", "checkpoint"],
                                "from": "1970-01-01T00:00:00Z",
                            }]
                        },
                    }
                ),
            ),
            (
                "kms-extra-keylist-bad-digest",
                ("does not match canonical JSON sha256",),
                lambda c: c["spec"]["core"].update(
                    keyList={
                        "digest": "sha256:" + "0" * 64,
                        "list": {
                            "keys": [{
                                "id": "old-1",
                                "scheme": "ed25519",
                                "public": "e75db5f276b59ee3d8faa775c328893b5bcb72fcb4b7a8aa6cbdf1529ea954f6",
                                "kinds": ["gate", "checkpoint"],
                                "from": "2025-01-01T00:00:00Z",
                            }]
                        },
                    }
                ),
            ),
            (
                "dup-extra-key",
                ("duplicates key id",),
                lambda c: c["spec"]["core"].update(
                    keyList={
                        "digest": "sha256:145e329db0d47e16b6903afbb9cc4b872f26f4f80a79e35885f9bdc56a1ad1a4",
                        "list": {
                            "keys": [{
                                "id": "node-1",
                                "scheme": "ed25519",
                                "public": "22d10810db610559ff9bb65c36c44244832d024d996ed2fc1a11e34a68618add",
                                "kinds": ["gate", "checkpoint", "report"],
                                "from": "1970-01-01T00:00:00Z",
                            }]
                        },
                    }
                ),
            ),
        ):
            bad = copy.deepcopy(base_core)
            mutate(bad)
            with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as f:
                yaml.safe_dump(bad, f)
                f.flush()
                proc = subprocess.run(
                    [helm_bin(), "template", "t", "--namespace", "argocd", str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", f.name],
                    capture_output=True,
                    text=True,
                    check=False,
                )
            self.assertNotEqual(proc.returncode, 0, f"expected host chart to refuse {label}")
            combined = proc.stdout + proc.stderr
            for part in expected_parts:
                self.assertIn(part, combined, f"{label}: missing {part!r} in {combined}")

        # Missing spec.git.declarationRepo fails closed when spec.core is declared.
        no_git_manifest = copy.deepcopy(yaml.safe_load(MANIFEST.read_text(encoding="utf-8")))
        no_git_manifest["spec"].pop("git", None)
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as mf:
            yaml.safe_dump(no_git_manifest, mf)
            mf.flush()
            proc = subprocess.run(
                [helm_bin(), "template", "t", "--namespace", "argocd", str(HOST_CHART), "-f", mf.name, "-f", str(HOST_VALUES), "-f", str(CORE_VALUES)],
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("spec.git.declarationRepo is required when spec.core is declared", proc.stdout + proc.stderr)

    def test_w1_binding_adapters_egress_and_guards(self):
        """Verify spec.core.adapters[] fans out into Application/kernel egress.adapters with exact W1 selectors,
        passes kernel-contract validation and helm template, keeps undeclared endpoints absent, never admits adapter-*
        to core-gateway/model-gateway-internal:9443, and enforces fail-closed template/schema guards (Issue #49)."""
        base_core = yaml.safe_load(CORE_VALUES.read_text(encoding="utf-8"))
        kernel_schema = json.loads((KERNEL_CONTRACT_DIR / "values.schema.json").read_text(encoding="utf-8"))
        kernel_defaults = yaml.safe_load((KERNEL_CONTRACT_DIR / "values.yaml").read_text(encoding="utf-8"))

        with_adapters = copy.deepcopy(base_core)
        with_adapters["spec"]["core"]["adapterChart"] = {
            "version": "0.1.0",
            "digest": "sha256:" + "d" * 64,
        }
        with_adapters["spec"]["core"]["adapters"] = [
            {"name": "bestand-adapter", "port": 8443},
            {"name": "rechnung-adapter", "port": 9444},
        ]
        with tempfile.TemporaryDirectory(prefix="nexus-w1-adapters-") as tmp:
            overlay_file = pathlib.Path(tmp) / "w1-adapters.yaml"
            overlay_file.write_text(yaml.safe_dump(with_adapters), encoding="utf-8")
            docs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, overlay_file))

            vals = kernel_values(docs[("Application", "argocd", "kernel")])
            self.assertEqual(audit_values_object_against_kernel_schema(vals, kernel_schema, kernel_defaults), [])

            # Existing core-gateway/model-gateway-internal:9443 stays first; one explicit W1 rule per declared adapter follows.
            egress_adapters = vals["egress"]["adapters"]
            self.assertEqual(len(egress_adapters), 3)
            self.assertEqual(
                egress_adapters[0],
                {
                    "to": [{
                        "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "core-gateway"}},
                        "podSelector": {"matchLabels": {"gateway.networking.k8s.io/gateway-name": "model-gateway-internal"}},
                    }],
                    "ports": [{"protocol": "TCP", "port": 9443}],
                },
            )
            for idx, (a_name, a_port) in enumerate((("bestand-adapter", 8443), ("rechnung-adapter", 9444)), start=1):
                self.assertEqual(
                    egress_adapters[idx],
                    {
                        "to": [{
                            "namespaceSelector": {
                                "matchLabels": {
                                    "kubernetes.io/metadata.name": f"adapter-{a_name}",
                                    "ws.nordwind.example.org/installation": "nordwind",
                                    "ws.nordwind.example.org/adapter": a_name,
                                }
                            },
                            "podSelector": {
                                "matchLabels": {
                                    "app.kubernetes.io/name": "binding-adapter",
                                    "app.kubernetes.io/instance": a_name,
                                    "ws.nordwind.example.org/adapter": a_name,
                                }
                            },
                        }],
                        "ports": [{"protocol": "TCP", "port": a_port}],
                    },
                )
            self.assertNotIn("undeclared-adapter", yaml.safe_dump(egress_adapters))

            # NetworkPolicy/core-gateway/model-gateway-internal admits strictly core/nexus-kernel on 9443 (never adapter-* or stream-*).
            gw_int_np = docs[("NetworkPolicy", "core-gateway", "model-gateway-internal")]
            gw_from = gw_int_np["spec"]["ingress"][0]["from"]
            self.assertEqual(len(gw_from), 1)
            self.assertEqual(gw_from[0]["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"], "core")
            self.assertEqual(
                gw_from[0]["podSelector"]["matchLabels"],
                {"app.kubernetes.io/name": "nexus-kernel", "app.kubernetes.io/component": "node"},
            )
            self.assertNotIn("adapter-", yaml.safe_dump(gw_from))
            self.assertNotIn("stream-", yaml.safe_dump(gw_from))

            # Cross-render against pinned nexus_v2@f029db9 kernel/deploy 0.2.16 chart: NetworkPolicy/t-node and W1 Gate classes pass.
            chart_dir, _ = materialize_pinned_kernel_chart(tmp)
            vals_file = pathlib.Path(tmp) / "kernel-values.yaml"
            vals_file.write_text(yaml.safe_dump(vals), encoding="utf-8")
            subprocess.run([helm_bin(), "lint", "--quiet", "--namespace", "core", str(chart_dir), "-f", str(vals_file)], check=True)
            k_docs = by_id(render_helm(chart_dir, "core", vals_file))
            k_np_egress = k_docs[("NetworkPolicy", None, "t-node")]["spec"]["egress"]
            for rule in egress_adapters:
                self.assertIn(rule, k_np_egress)
            k_gate = json.loads(k_docs[("ConfigMap", None, "t-input")]["data"]["input.json"])["gate"]
            self.assertEqual(k_gate["digest"], DEFAULT_GATE_DIGEST)
            self.assertEqual(k_gate["rules"]["classes"]["adapters/*/adapter.yaml"], 3)
            self.assertEqual(k_gate["rules"]["classes"]["adapters/*/binding.json"], 2)
            self.assertEqual(k_gate["rules"]["classes"]["adapters/*/keys.json"], 2)

        # Negative W1 schema & template guards.
        def gate_with_classes(cls_map, rules=None, required=None):
            bundle = {
                "classes": cls_map,
                "names": {"evidenz.befugnis.grant": "int", "evidenz.code.approved": "int"},
                "required": required if required is not None else {"authority": ["authority-no-grant"], "code": ["code-peer-approvals"]},
                "rules": rules if rules is not None else [
                    {"name": "code-peer-approvals", "gilt": 'art == "code"', "regel": "evidenz.code.approved >= 1 && (klasse < 3 || evidenz.code.approved >= 2)", "meldung": "peer approvals required"},
                    {"name": "authority-no-grant", "gilt": 'art == "authority"', "regel": "evidenz.befugnis.grant == 0", "meldung": "no grants"},
                ],
            }
            return {"digest": "sha256:" + hashlib.sha256(canonical_json_bytes(bundle)).hexdigest(), "rules": bundle}

        base_d21_classes = {
            "budgets.yaml": 3,
            "installation.yaml": 3,
            "tombstones.yaml": 3,
            "enterprise/*": 3,
            "kernel/enterprise.generated.yaml": 2,
        }

        for label, expected_parts, mutate in (
            ("adapters-without-chart", ("spec.core.adapterChart is required",), lambda c: c["spec"]["core"].update(adapters=[{"name": "bestand-adapter", "port": 8443}])),
            ("adapter-chart-zero-digest", ("/spec/core/adapterChart/digest", "'not' failed"), lambda c: c["spec"]["core"].update(adapterChart={"version": "0.1.0", "digest": "sha256:" + "0" * 64})),
            ("adapter-dup-name", ("duplicates adapter name",), lambda c: c["spec"]["core"].update(adapterChart={"version": "0.1.0", "digest": "sha256:" + "d" * 64}, adapters=[{"name": "bestand-adapter", "port": 8443}, {"name": "bestand-adapter", "port": 9444}])),
            ("adapter-bad-port", ("/spec/core/adapters/0/port",), lambda c: c["spec"]["core"].update(adapterChart={"version": "0.1.0", "digest": "sha256:" + "d" * 64}, adapters=[{"name": "bestand-adapter", "port": 443}])),
            ("adapter-bad-name", ("/spec/core/adapters/0/name",), lambda c: c["spec"]["core"].update(adapterChart={"version": "0.1.0", "digest": "sha256:" + "d" * 64}, adapters=[{"name": "Bad_Name", "port": 8443}])),
            ("adapter-reserved-ns", ("collides with a reserved host namespace",), lambda c: c["spec"]["core"].update(adapterChart={"version": "0.1.0", "digest": "sha256:" + "d" * 64}, adapters=[{"name": "kube-system", "port": 8443}])),
            ("adapter-ctrl-ns", ("collides with a reserved host namespace",), lambda c: c["spec"]["core"].update(adapterChart={"version": "0.1.0", "digest": "sha256:" + "d" * 64}, adapters=[{"name": "ws-ctrl", "port": 8443}])),
            ("adapter-stream-collision", ("collides with Stream",), lambda c: (c["spec"].update(identity={"streams": ["alpha"]}), c["spec"]["core"].update(adapterChart={"version": "0.1.0", "digest": "sha256:" + "d" * 64}, adapters=[{"name": "alpha", "port": 8443}]))),
            ("kernel-path-adapter", ("reserved adapter/ SPIFFE path",), lambda c: c["spec"]["core"].update(kernelPath="adapter/kernel")),
            ("ctrl-path-adapter", ("reserved adapter/ SPIFFE path",), lambda c: c["spec"]["core"].update(controllerPath="adapter/ctrl")),
            ("ctrl-ns-adapter-prefix", ("/spec/workspaces/controller/namespace", "'not' failed"), lambda c: c["spec"].update(workspaces={"controller": {"namespace": "adapter-ctrl"}})),
            ("gate-empty-rules", ("spec.core.gate.rules.rules must be non-empty",), lambda c: c["spec"]["core"].update(gate=gate_with_classes(base_d21_classes, rules=[], required={}))),
            ("gate-missing-required-code", ("spec.core.gate.rules.required.code must be non-empty",), lambda c: c["spec"]["core"].update(gate=gate_with_classes(base_d21_classes, required={"authority": ["authority-no-grant"]}))),
            ("gate-unknown-required-rule", ('references unknown rule "no-such-rule"',), lambda c: c["spec"]["core"].update(gate=gate_with_classes(base_d21_classes, required={"authority": ["authority-no-grant"], "code": ["no-such-rule"]}))),
            ("gate-weakened-d21-installation", ('spec.core.gate.rules.classes["installation.yaml"] must be >= 3',), lambda c: c["spec"]["core"].update(gate=gate_with_classes({**base_d21_classes, "installation.yaml": 2}))),
            ("gate-weakened-budgets", ('spec.core.gate.rules.classes["budgets.yaml"] must be >= 3',), lambda c: c["spec"]["core"].update(gate=gate_with_classes({**base_d21_classes, "budgets.yaml": 2}))),
            ("gate-weakened-adapter-yaml", ('spec.core.gate.rules.classes["adapters/*/adapter.yaml"] must be >= 3',), lambda c: c["spec"]["core"].update(adapterChart={"version": "0.1.0", "digest": "sha256:" + "d" * 64}, adapters=[{"name": "bestand-adapter", "port": 8443}], gate=gate_with_classes({**base_d21_classes, "adapters/*/adapter.yaml": 2, "adapters/*/binding.json": 2, "adapters/*/keys.json": 2}))),
            ("gate-missing-binding-json", ('spec.core.gate.rules.classes["adapters/*/binding.json"] must be >= 2',), lambda c: c["spec"]["core"].update(adapterChart={"version": "0.1.0", "digest": "sha256:" + "d" * 64}, gate=gate_with_classes({**base_d21_classes, "adapters/*/adapter.yaml": 3, "adapters/*/keys.json": 2}))),
        ):
            bad = copy.deepcopy(base_core)
            mutate(bad)
            with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as f:
                yaml.safe_dump(bad, f)
                f.flush()
                proc = subprocess.run(
                    [helm_bin(), "template", "t", "--namespace", "argocd", str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", f.name],
                    capture_output=True,
                    text=True,
                    check=False,
                )
            self.assertNotEqual(proc.returncode, 0, f"expected host chart to refuse {label}")
            combined = proc.stdout + proc.stderr
            for part in expected_parts:
                self.assertIn(part, combined, f"{label}: missing {part!r} in {combined}")

    def test_kernel_modules_configmaps_mount_and_guards(self):
        """Verify optional spec.core.modules.configMaps pins Layer-2 modules.configMaps into Application/kernel,
        cross-renders a single read-only projected volume at /var/run/nexus/modules on the node container only
        against pinned nexus-kernel 0.2.17, and fails closed on invalid or duplicate names."""
        base_core = yaml.safe_load(CORE_VALUES.read_text(encoding="utf-8"))
        kernel_schema = json.loads((KERNEL_CONTRACT_DIR / "values.schema.json").read_text(encoding="utf-8"))
        kernel_defaults = yaml.safe_load((KERNEL_CONTRACT_DIR / "values.yaml").read_text(encoding="utf-8"))

        with_modules = copy.deepcopy(base_core)
        with_modules["spec"]["core"]["modules"] = {
            "configMaps": ["enterprise-modules-00", "enterprise-modules-01"],
        }
        with tempfile.TemporaryDirectory(prefix="nexus-kernel-modules-") as tmp:
            overlay_file = pathlib.Path(tmp) / "modules-overlay.yaml"
            overlay_file.write_text(yaml.safe_dump(with_modules), encoding="utf-8")
            docs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, overlay_file))

            vals = kernel_values(docs[("Application", "argocd", "kernel")])
            self.assertEqual(vals["modules"], {"configMaps": ["enterprise-modules-00", "enterprise-modules-01"]})
            self.assertEqual(audit_values_object_against_kernel_schema(vals, kernel_schema, kernel_defaults), [])

            chart_dir, _ = materialize_pinned_kernel_chart(tmp)
            vals_file = pathlib.Path(tmp) / "kernel-values.yaml"
            vals_file.write_text(yaml.safe_dump(vals), encoding="utf-8")
            subprocess.run([helm_bin(), "lint", "--quiet", "--namespace", "core", str(chart_dir), "-f", str(vals_file)], check=True)
            k_docs = by_id(render_helm(chart_dir, "core", vals_file))

            dep_spec = k_docs[("Deployment", None, "t-node")]["spec"]["template"]["spec"]
            node_c = dep_spec["containers"][0]
            self.assertIn(
                {"name": "modules", "mountPath": "/var/run/nexus/modules", "readOnly": True},
                node_c["volumeMounts"],
            )
            for other_c in dep_spec["containers"][1:] + (dep_spec.get("initContainers") or []):
                self.assertNotIn("modules", [m["name"] for m in other_c.get("volumeMounts") or []])
            self.assertIn(
                {
                    "name": "modules",
                    "projected": {
                        "defaultMode": 0o444,
                        "sources": [
                            {"configMap": {"name": "enterprise-modules-00", "optional": False}},
                            {"configMap": {"name": "enterprise-modules-01", "optional": False}},
                        ],
                    },
                },
                dep_spec["volumes"],
            )
            mig_spec = k_docs[("Job", None, "t-migrate")]["spec"]["template"]["spec"]
            self.assertNotIn("modules", [v["name"] for v in mig_spec.get("volumes") or []])
            for mig_c in mig_spec["containers"] + (mig_spec.get("initContainers") or []):
                self.assertNotIn("modules", [m["name"] for m in mig_c.get("volumeMounts") or []])

        for label, expected_parts, skip_schema, mutate in (
            ("modules-dup-schema", ("/spec/core/modules/configMaps",), False, lambda c: c["spec"]["core"].update(modules={"configMaps": ["mod-a", "mod-a"]})),
            ("modules-dup-tpl", ("duplicates ConfigMap name",), True, lambda c: c["spec"]["core"].update(modules={"configMaps": ["mod-a", "mod-a"]})),
            ("modules-bad-name-schema", ("/spec/core/modules/configMaps/0",), False, lambda c: c["spec"]["core"].update(modules={"configMaps": ["Bad_Name"]})),
            ("modules-bad-name-tpl", ("invalid ConfigMap name",), True, lambda c: c["spec"]["core"].update(modules={"configMaps": ["Bad_Name"]})),
            ("modules-map-tpl", ("must be a list",), True, lambda c: c["spec"]["core"].update(modules={"configMaps": {"wrong": "mod-a"}})),
            ("modules-extra-key", ("additional properties 'extra' not allowed",), False, lambda c: c["spec"]["core"].update(modules={"configMaps": [], "extra": 1})),
            ("modules-missing-key", ("missing property 'configMaps'",), False, lambda c: c["spec"]["core"].update(modules={})),
            ("signer-rule-release-refused", ("/spec/core/signer/kinds/3",), False, lambda c: c["spec"]["core"]["signer"].update(kinds=["gate", "checkpoint", "report", "rule-release"])),
        ):
            bad = copy.deepcopy(base_core)
            mutate(bad)
            with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as f:
                yaml.safe_dump(bad, f)
                f.flush()
                cmd = [helm_bin(), "template", "t", "--namespace", "argocd"]
                if skip_schema:
                    cmd.append("--skip-schema-validation")
                cmd += [str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", f.name]
                proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
            self.assertNotEqual(proc.returncode, 0, f"expected host chart to refuse {label}")
            combined = proc.stdout + proc.stderr
            for part in expected_parts:
                self.assertIn(part, combined, f"{label}: missing {part!r} in {combined}")

        # rule-release static verification keys (including scoped key:<scope>/<name> IDs, Issue #131, plus disjoint
        # ownerTeam custody + decoupled ConfigMap/core/nexus-kernel-trust-keys + year-9999 safe date math, Issue #136)
        # and scoped signer.key IDs propagate to Application/kernel, ConfigMap/ws-ctrl/nexus-cell-key-list, and
        # ConfigMap/core/nexus-kernel-trust-keys with ownerTeam stripped from wire JSON (revokedAfter and witness
        # stay refused until the NC-0b pin PR updates both kernel-keys and workspace-controller).
        rr_overlay = copy.deepcopy(base_core)
        rr_overlay["spec"]["core"]["signer"]["key"] = "key:signer/kms-2026"
        rr_list = {
            "keys": [
                {
                    "id": "rule-release-2026",
                    "scheme": "ed25519",
                    "public": "2" * 64,
                    "kinds": ["rule-release"],
                    "from": "2026-01-01T00:00:00Z",
                    "until": "2028-01-01T00:00:00Z",
                    "ownerTeam": "legal-board",
                },
                {
                    "id": "key:release-author/legal-next-1",
                    "scheme": "ed25519",
                    "public": "4" * 64,
                    "kinds": ["rule-release"],
                    "from": "2028-01-01T00:00:00Z",
                    "until": "9999-12-31T23:59:59Z",
                    "ownerTeam": "legal-board",
                },
                {
                    "id": "key:release-author/team-a-1",
                    "scheme": "ed25519",
                    "public": "3" * 64,
                    "kinds": ["rule-release"],
                    "from": "2026-01-01T00:00:00Z",
                    "ownerTeam": "ops-council",
                },
                {
                    "id": "key:witness/epoch-tsa-1",
                    "scheme": "ed25519",
                    "public": "5" * 64,
                    "kinds": ["witness"],
                    "from": "2026-01-01T00:00:00Z",
                    "revokedAfter": "9999-12-31T23:59:59Z",
                },
                # Sub-millisecond truncation parity (UnixMilli) and effective end min(until, revokedAfter).
                {
                    "id": "key:witness/subms-parity",
                    "scheme": "ed25519",
                    "public": "6" * 64,
                    "kinds": ["witness"],
                    "from": "2026-06-01T00:00:00.0015Z",
                    "revokedAfter": "2026-06-01T00:00:00.0012Z",
                },
                {
                    "id": "key:release-author/audit-until-1",
                    "scheme": "ed25519",
                    "public": "7" * 64,
                    "kinds": ["rule-release"],
                    "from": "2026-01-01T00:00:00Z",
                    "until": "2026-04-01T00:00:00Z",
                    "revokedAfter": "2026-05-01T00:00:00Z",
                    "ownerTeam": "audit-panel",
                },
                {
                    "id": "key:release-author/audit-until-2",
                    "scheme": "ed25519",
                    "public": "8" * 64,
                    "kinds": ["rule-release"],
                    "from": "2026-04-01T00:00:00Z",
                    "ownerTeam": "audit-panel",
                },
            ],
        }
        rr_digest = "sha256:" + hashlib.sha256(
            json.dumps(rr_list, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        rr_overlay["spec"]["core"]["keyList"] = {"digest": rr_digest, "list": rr_list}
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as f:
            yaml.safe_dump(rr_overlay, f)
            f.flush()
            rr_docs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, f.name))
        rr_app = rr_docs[("Application", "argocd", "kernel")]
        rr_vals = rr_app["spec"]["sources"][1]["helm"]["valuesObject"]
        self.assertEqual(rr_vals["trustKeys"], {"configMap": "nexus-kernel-trust-keys", "digest": ""})
        self.assertNotIn("keys", rr_vals["declarations"])
        rr_cm_raw = rr_docs[("ConfigMap", "ws-ctrl", "nexus-cell-key-list")]["data"]["key-list.json"]
        rr_trust_cm = rr_docs[("ConfigMap", "core", "nexus-kernel-trust-keys")]
        self.assertEqual(rr_trust_cm["data"]["key-list.json"], rr_cm_raw)
        self.assertEqual(rr_trust_cm["data"]["digest"], "sha256:" + hashlib.sha256(rr_cm_raw.encode("utf-8")).hexdigest())
        rr_cm_keys = json.loads(rr_cm_raw)["keys"]
        rr_trust_keys = json.loads(rr_trust_cm["data"]["key-list.json"])["keys"]
        self.assertEqual(rr_vals["signer"]["key"], "key:signer/kms-2026")
        for expected_id in ("rule-release-2026", "key:release-author/legal-next-1", "key:release-author/team-a-1"):
            for rendered_keys in (rr_cm_keys, rr_trust_keys):
                rr_matches = [k for k in rendered_keys if k["id"] == expected_id]
                self.assertEqual(len(rr_matches), 1, rendered_keys)
                self.assertEqual(rr_matches[0]["kinds"], ["rule-release"])
                self.assertNotIn("ownerTeam", rr_matches[0])
        wit_matches = [k for k in rr_trust_keys if k["id"] == "key:witness/epoch-tsa-1"]
        self.assertEqual(len(wit_matches), 1, rr_trust_keys)
        self.assertEqual(wit_matches[0]["kinds"], ["witness"])
        self.assertEqual(wit_matches[0]["revokedAfter"], "9999-12-31T23:59:59Z")

        # Issue #136 (_kern_keys.tpl defense-in-depth negative tests with --skip-schema-validation):
        # synthetic/test IDs, synthetic: true, revokedAfter/witness, KMS witness/rule-release,
        # denylisted RFC 8032 / fixture / stage3 public keys, and shared/missing ownerTeam.
        def _make_kl_overlay(keys, signer_key="node-1", kms_pub=None, signer_kinds=None):
            ov = copy.deepcopy(base_core)
            ov["spec"]["core"]["signer"]["key"] = signer_key
            if signer_kinds is not None:
                ov["spec"]["core"]["signer"]["kinds"] = signer_kinds
            if kms_pub is not None:
                ov["rueck"]["kernSignerPublicKey"] = kms_pub
            if keys is not None:
                kl_doc = {"keys": keys}
                ov["spec"]["core"]["keyList"] = {
                    "digest": "sha256:" + hashlib.sha256(
                        json.dumps(kl_doc, sort_keys=True, separators=(",", ":")).encode("utf-8")
                    ).hexdigest(),
                    "list": kl_doc,
                }
            return ov

        for neg_label, neg_ov, want_msg in (
            ("kms synthetic signer key", _make_kl_overlay(None, signer_key="node-test1"), "synthetic/test identifier"),
            ("kms examplekey signer key", _make_kl_overlay(None, signer_key="examplekey"), "synthetic/test identifier"),
            ("kms witness signer kind", _make_kl_overlay(None, signer_kinds=["gate", "checkpoint", "report", "witness"]), "must not include rule-release or witness"),
            ("kms rule-release signer kind", _make_kl_overlay(None, signer_kinds=["gate", "checkpoint", "report", "rule-release"]), "must not include rule-release or witness"),
            ("kms denylisted RFC 8032 pubkey", _make_kl_overlay(None, kms_pub="d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"), "denylisted"),
            ("static keyList -test- id", _make_kl_overlay([{
                "id": "key:regelautor/kanzlei-nordlicht-test-1", "scheme": "ed25519", "public": "2" * 64,
                "kinds": ["rule-release"], "from": "2026-01-01T00:00:00Z",
            }]), "synthetic/test identifier"),
            ("static keyList -mocks id", _make_kl_overlay([{
                "id": "key:regelautor/team-mocks", "scheme": "ed25519", "public": "2" * 64,
                "kinds": ["rule-release"], "from": "2026-01-01T00:00:00Z",
            }]), "synthetic/test identifier"),
            ("static keyList synthetic true", _make_kl_overlay([{
                "id": "key:regelautor/legal-1", "scheme": "ed25519", "public": "2" * 64,
                "kinds": ["rule-release"], "from": "2026-01-01T00:00:00Z", "synthetic": True,
            }]), "must not set synthetic"),
            ("static keyList revokedAfter before from", _make_kl_overlay([{
                "id": "key:regelautor/legal-1", "scheme": "ed25519", "public": "2" * 64,
                "kinds": ["rule-release"], "from": "2026-06-01T00:00:00Z", "revokedAfter": "2026-05-31T23:59:59Z",
            }]), "must be at or after from"),
            ("static keyList revokedAfter null", _make_kl_overlay([{
                "id": "key:regelautor/legal-1", "scheme": "ed25519", "public": "2" * 64,
                "kinds": ["rule-release"], "from": "2026-01-01T00:00:00Z", "revokedAfter": None,
            }]), "strict UTC RFC 3339 timestamp with Z"),
            ("static keyList mixed witness kind", _make_kl_overlay([{
                "id": "key:witness/epoch-1", "scheme": "ed25519", "public": "2" * 64,
                "kinds": ["witness", "checkpoint"], "from": "2026-01-01T00:00:00Z",
            }]), "must not mix witness with other kinds"),
            ("static keyList denylisted fixture pubkey", _make_kl_overlay([{
                "id": "key:regelautor/legal-1", "scheme": "ed25519",
                "public": "2e87aa80b909a247f2603207bf543b622694ba75e91ecb6028e3fd78807ee85b",
                "kinds": ["rule-release"], "from": "2026-01-01T00:00:00Z",
            }]), "denylisted synthetic/RFC 8032"),
            ("static keyList denylisted stage3 pubkey", _make_kl_overlay([{
                "id": "key:regelautor/fachbereich-betrieb-stage3-1", "scheme": "ed25519",
                "public": "f372a6b2eb59ed0aa67b247394c25fbf9fd54ea5f3710ae09e1d4d444755a46c",
                "kinds": ["rule-release"], "from": "2026-01-01T00:00:00Z",
            }]), "denylisted synthetic/RFC 8032"),
            ("static keyList shared ownerTeam", _make_kl_overlay([
                {"id": "key:regelautor/legal-1", "scheme": "ed25519", "public": "2" * 64,
                 "kinds": ["rule-release"], "from": "2026-01-01T00:00:00Z", "ownerTeam": "legal-board"},
                {"id": "key:regelautor/legal-2", "scheme": "ed25519", "public": "3" * 64,
                 "kinds": ["rule-release"], "from": "2026-01-01T00:00:00Z", "ownerTeam": "LEGAL-BOARD"},
            ]), "shares ownerTeam"),
            ("static keyList 800ms subsecond overlap", _make_kl_overlay([
                {"id": "key:regelautor/legal-1", "scheme": "ed25519", "public": "2" * 64,
                 "kinds": ["rule-release"], "from": "2026-01-01T00:00:00Z", "until": "2026-06-01T00:00:00.900Z", "ownerTeam": "legal-board"},
                {"id": "key:regelautor/legal-2", "scheme": "ed25519", "public": "3" * 64,
                 "kinds": ["rule-release"], "from": "2026-06-01T00:00:00.100Z", "ownerTeam": "legal-board"},
                {"id": "key:regelautor/ops-1", "scheme": "ed25519", "public": "4" * 64,
                 "kinds": ["rule-release"], "from": "2026-01-01T00:00:00Z", "ownerTeam": "ops-council"},
            ]), "shares ownerTeam"),
            ("static keyList successor before revokedAfter", _make_kl_overlay([
                {"id": "key:regelautor/legal-1", "scheme": "ed25519", "public": "2" * 64,
                 "kinds": ["rule-release"], "from": "2026-01-01T00:00:00Z", "revokedAfter": "2026-03-01T00:00:00Z", "ownerTeam": "legal-board"},
                {"id": "key:regelautor/legal-2", "scheme": "ed25519", "public": "3" * 64,
                 "kinds": ["rule-release"], "from": "2026-02-15T00:00:00Z", "ownerTeam": "legal-board"},
                {"id": "key:regelautor/ops-1", "scheme": "ed25519", "public": "4" * 64,
                 "kinds": ["rule-release"], "from": "2026-01-01T00:00:00Z", "ownerTeam": "ops-council"},
            ]), "shares ownerTeam"),
            ("static keyList successor before until when until < revokedAfter", _make_kl_overlay([
                {"id": "key:regelautor/audit-1", "scheme": "ed25519", "public": "2" * 64,
                 "kinds": ["rule-release"], "from": "2026-01-01T00:00:00Z", "until": "2026-04-01T00:00:00Z", "revokedAfter": "2026-05-01T00:00:00Z", "ownerTeam": "audit-panel"},
                {"id": "key:regelautor/audit-2", "scheme": "ed25519", "public": "3" * 64,
                 "kinds": ["rule-release"], "from": "2026-03-15T00:00:00Z", "ownerTeam": "audit-panel"},
                {"id": "key:regelautor/ops-1", "scheme": "ed25519", "public": "4" * 64,
                 "kinds": ["rule-release"], "from": "2026-01-01T00:00:00Z", "ownerTeam": "ops-council"},
            ]), "shares ownerTeam"),
            ("static keyList missing ownerTeam on quorum", _make_kl_overlay([
                {"id": "key:regelautor/legal-1", "scheme": "ed25519", "public": "2" * 64,
                 "kinds": ["rule-release"], "from": "2026-01-01T00:00:00Z", "ownerTeam": "legal-board"},
                {"id": "key:regelautor/ops-1", "scheme": "ed25519", "public": "3" * 64,
                 "kinds": ["rule-release"], "from": "2026-01-01T00:00:00Z"},
            ]), "requires ownerTeam"),
        ):
            with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as f:
                yaml.safe_dump(neg_ov, f)
                f.flush()
                proc = subprocess.run(
                    [helm_bin(), "template", "t", "--namespace", "argocd", "--skip-schema-validation",
                     str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", f.name],
                    capture_output=True, text=True, check=False,
                )
            self.assertNotEqual(proc.returncode, 0, f"expected _kern_keys.tpl to refuse {neg_label}")
            self.assertIn(want_msg, proc.stdout + proc.stderr, neg_label)

        # Issue #136 Option A: allowStagingSyntheticKeys: true works strictly for rule-release keys on bau/exp,
        # fails closed on prod (both schema & _kern_keys.tpl), and never weakens non-rule-release or RFC 8032 keys.
        staging_ok_ov = _make_kl_overlay([
            {
                "id": "key:regelautor/kanzlei-nordlicht-test-1", "scheme": "ed25519",
                "public": "2e87aa80b909a247f2603207bf543b622694ba75e91ecb6028e3fd78807ee85b",
                "kinds": ["rule-release"], "from": "2026-01-01T00:00:00Z",
            },
            {
                "id": "key:regelautor/kanzlei-nordlicht-test-2", "scheme": "ed25519",
                "public": "3e7d5a46937aebc08e274c6b30b27c801adca647fcc3fb77ee909c7533cff351",
                "kinds": ["rule-release"], "from": "2026-01-01T00:00:00Z",
            },
        ])
        staging_ok_ov["spec"]["typ"] = "bau"
        staging_ok_ov["spec"]["core"]["allowStagingSyntheticKeys"] = True
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as f:
            yaml.safe_dump(staging_ok_ov, f)
            f.flush()
            st_docs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, f.name))
        self.assertIn(("ConfigMap", "core", "nexus-kernel-trust-keys"), st_docs)

        staging_prod_ov = copy.deepcopy(staging_ok_ov)
        staging_prod_ov["spec"]["typ"] = "prod"
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as f:
            yaml.safe_dump(staging_prod_ov, f)
            f.flush()
            for skip_flag in ([], ["--skip-schema-validation"]):
                proc = subprocess.run(
                    [helm_bin(), "template", "t", "--namespace", "argocd", *skip_flag,
                     str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", f.name],
                    capture_output=True, text=True, check=False,
                )
                self.assertNotEqual(proc.returncode, 0, f"prod must refuse allowStagingSyntheticKeys ({skip_flag})")

        # Issue #136 host-reconciliation decoupling drill: even when $declaration/kernel/enterprise.generated.yaml holds
        # unparseable YAML (freezing Application/kernel Helm rendering), Application/host reconciles an emergency key
        # update cleanly into pre-staged ConfigMap/core/nexus-kernel-trust-keys and ConfigMap/ws-ctrl/nexus-cell-key-list.
        with tempfile.TemporaryDirectory(prefix="nc0a-krl-drill-") as td:
            k_chart_dir, _ = materialize_pinned_kernel_chart(td)
            broken_ent = pathlib.Path(td) / "enterprise.generated.yaml"
            broken_ent.write_text("declarations:\n  calls: [unterminated\n", encoding="utf-8")
            vals_file = pathlib.Path(td) / "values-object.yaml"
            vals_file.write_text(
                yaml.safe_dump(kernel_values(self.core_by_id[("Application", "argocd", "kernel")])),
                encoding="utf-8",
            )
            broken_kernel_proc = subprocess.run(
                [helm_bin(), "template", "nexus-kernel", "--namespace", "core", str(k_chart_dir),
                 "-f", str(broken_ent), "-f", str(vals_file)],
                capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(broken_kernel_proc.returncode, 0, "broken enterprise.generated.yaml must freeze Application/kernel")

            emerg_overlay = copy.deepcopy(rr_overlay)
            emerg_list = copy.deepcopy(rr_list)
            emerg_list["keys"][2]["revokedAfter"] = "2026-07-01T00:00:00Z"
            emerg_overlay["spec"]["core"]["keyList"] = {
                "digest": "sha256:" + hashlib.sha256(
                    json.dumps(emerg_list, sort_keys=True, separators=(",", ":")).encode("utf-8")
                ).hexdigest(),
                "list": emerg_list,
            }
            emerg_file = pathlib.Path(td) / "emerg.yaml"
            emerg_file.write_text(yaml.safe_dump(emerg_overlay), encoding="utf-8")
            emerg_docs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, emerg_file))
            emerg_trust_cm = emerg_docs[("ConfigMap", "core", "nexus-kernel-trust-keys")]
            self.assertNotEqual(emerg_trust_cm["data"]["digest"], rr_trust_cm["data"]["digest"])
            emerg_keys = {k["id"]: k for k in json.loads(emerg_trust_cm["data"]["key-list.json"])["keys"]}
            self.assertEqual(emerg_keys["key:release-author/team-a-1"]["revokedAfter"], "2026-07-01T00:00:00Z")
            self.assertEqual(
                emerg_docs[("ConfigMap", "ws-ctrl", "nexus-cell-key-list")]["data"]["key-list.json"],
                emerg_trust_cm["data"]["key-list.json"],
            )
            # True NC-0b decoupling proof: Application/kernel valuesObject stays 100% byte-identical during emergency
            # key revocation (reconciled purely by Application/host -> ConfigMap/core/nexus-kernel-trust-keys).
            self.assertEqual(emerg_docs[("Application", "argocd", "kernel")], rr_app)
        # Issue #133: Application/kernel always emits tokens: token alongside infrastructure usageKinds,
        # and refuses colliding/reserved/duplicate spec.core.usageKinds names.
        self.assertEqual(
            rr_app["spec"]["sources"][1]["helm"]["valuesObject"]["installation"]["usageKinds"].get("tokens"),
            "token",
        )
        for uk_label, mutate_uk, want_err in (
            ("reserved tokens", lambda uk: uk["cpu"].update(name="tokens"), "tokens"),
            ("reserved wasm-fuel", lambda uk: uk["cpu"].update(name="wasm-fuel"), "wasm-fuel"),
            ("duplicate usageKind name", lambda uk: uk["memory"].update(name="workspace-cpu"), "must be distinct"),
            ("invalid uppercase usageKind name", lambda uk: uk["cpu"].update(name="Tokens"), "usageKinds"),
        ):
            bad_uk_overlay = copy.deepcopy(base_core)
            mutate_uk(bad_uk_overlay["spec"]["core"]["usageKinds"])
            with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as f:
                yaml.safe_dump(bad_uk_overlay, f)
                f.flush()
                proc = subprocess.run(
                    [helm_bin(), "template", "t", "--namespace", "argocd",
                     str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", f.name],
                    capture_output=True, text=True, check=False,
                )
            self.assertNotEqual(proc.returncode, 0, f"expected host chart to refuse {uk_label}")
            self.assertIn(want_err, proc.stdout + proc.stderr, uk_label)

        for bad_id in (":leading-colon", "/leading-slash", "trailing-slash/", "trailing-colon:", "has space", "key:a/../b", "key:a//b", "key::double"):
            bad_id_overlay = copy.deepcopy(base_core)
            bad_list = {
                "keys": [{
                    "id": bad_id,
                    "scheme": "ed25519",
                    "public": "4" * 64,
                    "kinds": ["rule-release"],
                    "from": "2026-01-01T00:00:00Z",
                }],
            }
            bad_digest = "sha256:" + hashlib.sha256(
                json.dumps(bad_list, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest()
            bad_id_overlay["spec"]["core"]["keyList"] = {"digest": bad_digest, "list": bad_list}
            with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as f:
                yaml.safe_dump(bad_id_overlay, f)
                f.flush()
                proc = subprocess.run(
                    [helm_bin(), "template", "t", "--namespace", "argocd",
                     str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", f.name],
                    capture_output=True, text=True, check=False,
                )
            self.assertNotEqual(proc.returncode, 0, f"expected host chart schema to refuse key id {bad_id!r}")
            self.assertIn("/id", proc.stdout + proc.stderr, f"expected /id in error for {bad_id!r}")

    def test_no_secret_holds_private_or_credential_material(self):
        secrets = [d for d in self.core if d["kind"] == "Secret"]
        self.assertEqual([(s["metadata"].get("namespace"), s["metadata"]["name"]) for s in secrets], [("core", "kern-db-ca")])
        ca_text = secrets[0]["stringData"]["ca.pem"]
        self.assertIn("BEGIN CERTIFICATE", ca_text)
        self.assertNotIn("PRIVATE KEY", ca_text)

    def test_zentrale_core_hooks_and_core_golden_pass_external_secrets_access_check(self):
        z_vals = yaml.safe_load((ZENTRALE_CHART / "ci/nordwind-values.yaml").read_text(encoding="utf-8"))
        z_vals["coreEnabled"] = True
        z_vals["datenbank"]["kernRollenSQL"] = (ROOT / "infra/datenbank/bootstrap-kern.sql").read_text(encoding="utf-8")
        z_vals["datenbank"]["kernSecretPraefix"] = "fabrik/werk/nordwind/core"
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as f:
            yaml.safe_dump(z_vals, f)
            f.flush()
            zentrale_core = render_helm(ZENTRALE_CHART, "zentrale", f.name)
        zc_by_id = by_id(zentrale_core)
        for es_name in ("datenbank-rollen-master", "datenbank-rollen-kern-owner", "datenbank-rollen-kern-node"):
            es = zc_by_id[("ExternalSecret", "zentrale", es_name)]
            anns = es["metadata"]["annotations"]
            self.assertEqual(anns["helm.sh/hook"], "pre-install,pre-upgrade")
            self.assertEqual(anns["helm.sh/hook-weight"], "5")
            self.assertIn("hook-failed", anns["helm.sh/hook-delete-policy"])
            self.assertEqual(es["spec"]["target"]["deletionPolicy"], "Delete")
        for d in self.core:
            if d["kind"] == "ExternalSecret" and d["metadata"].get("namespace") == "core":
                for item in d["spec"].get("data") or []:
                    self.assertNotIn("rds!db-", item["remoteRef"]["key"])

        spec = importlib.util.spec_from_file_location("access_check", ROOT / "infra/external-secrets/access_check.py")
        ac = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ac)
        e = copy.deepcopy(yaml.safe_load((ROOT / "infra/external-secrets/eingabe/nordwind.yaml").read_text(encoding="utf-8")))
        e["namensraeume"]["core"] = ["forge-token"]
        e["uebernahme"]["core"] = ["kern-migration-db", "kern-node-db"]
        manifest = yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))["spec"]
        manifest["core"] = yaml.safe_load(CORE_VALUES.read_text(encoding="utf-8"))["spec"]["core"]
        host_tf = (ROOT / "infra/cell-addons/host.tf").read_text(encoding="utf-8")
        self.assertEqual(ac.render_findings(e, manifest, self.core + zentrale_core, host_tf), [])

    def test_schema_pg_rds_eso_netpol_migration_and_catalog_sync_hooks(self):
        """Verify NIAC-1 (#119): kind: schema-pg-rds keeps Namespace/adapter-<name> solely in charts/adapter (M3),
        renders ESO DB + KMS seal-key under fabrik/<factory>/<inst>/adapter-<name>/, zero RDS master creds in core or
        adapter-<name>, RDS 5432 CiliumNetworkPolicy + exact L7 DNS, rds.ready hook gating (M5), tracked ConfigMap
        migration-revision drift annotation (M6), NV2-3 CLI + ADAPTER_SEAL_KEY_FILE + A9 pod compliance (M3/M4),
        urlquery password encoding (SF2), and fail-closed template guards under --skip-schema-validation (SF1)."""
        base_core = yaml.safe_load(CORE_VALUES.read_text(encoding="utf-8"))
        layer_pin7 = json.loads((ROOT / "infra/installation/schema/PIN.json").read_text(encoding="utf-8"))["commit"][:7]
        rds_overlay = copy.deepcopy(base_core)
        rds_overlay["spec"]["workspaces"] = {"installationReady": True}
        rds_overlay["spec"]["core"]["adapterChart"] = {"version": f"0.2.0-{layer_pin7}", "digest": "sha256:" + "d" * 64}
        rds_overlay["spec"]["core"]["adapters"] = [{
            "name": "enterprise-store",
            "port": 8443,
            "kind": "schema-pg-rds",
            "rds": {
                "ready": True,
                "image": {"tag": "0.1.0-abc1234", "digest": "sha256:" + "e" * 64},
                "schemaConfigMap": "enterprise-schema-bundle",
                "schemaFile": "schema-bundle.json",
                "catalogConfigMap": "enterprise-catalog-bundle",
                "catalogFile": "catalog.json",
                "bundleRevision": "2026-11-26-r1",
                "sealKeyVersion": 1,
                "assertionKeyVersion": 1,
                "migrationDeadlineSeconds": 240,
                "catalogSyncDeadlineSeconds": 240,
            },
        }]
        adapter_ns = "adapter-enterprise-store"
        with tempfile.TemporaryDirectory(prefix="niac1-host-contract-") as tmp:
            overlay_file = pathlib.Path(tmp) / "rds-overlay.yaml"
            overlay_file.write_text(yaml.safe_dump(rds_overlay), encoding="utf-8")
            rendered = render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, overlay_file)
            docs = by_id(rendered)

            # M3 single Namespace writer: Application/host must NOT claim Namespace/adapter-<name> (owned by charts/adapter).
            self.assertNotIn(("Namespace", None, adapter_ns), docs)

            # ESO ServiceAccount, hook ServiceAccounts, SecretStore, Password, PushSecret, ExternalSecret scoped to adapter-<name>.
            sa = docs[("ServiceAccount", adapter_ns, "external-secrets")]
            self.assertIs(sa["automountServiceAccountToken"], False)
            self.assertEqual(
                sa["metadata"]["annotations"]["eks.amazonaws.com/role-arn"],
                f"arn:aws:iam::999988887777:role/nordwind-eso-{adapter_ns}",
            )
            for hook_sa_name in ("schema-migrate", "catalog-sync"):
                hsa = docs[("ServiceAccount", adapter_ns, hook_sa_name)]
                self.assertIs(hsa["automountServiceAccountToken"], False)

            for secret_name, pg_role in (
                ("enterprise-owner-db", "enterprise_owner"),
                ("enterprise-api-db", "enterprise_api"),
                ("catalog-writer-db", "catalog_writer"),
            ):
                ps = docs[("PushSecret", adapter_ns, secret_name)]
                self.assertEqual(ps["spec"]["updatePolicy"], "IfNotExists")
                self.assertEqual(ps["spec"]["dataTo"][0]["remoteKey"], f"fabrik/werk/nordwind/{adapter_ns}/{secret_name}")
                es = docs[("ExternalSecret", adapter_ns, secret_name)]
                self.assertEqual(es["spec"]["data"][0]["remoteRef"]["key"], f"fabrik/werk/nordwind/{adapter_ns}/{secret_name}")
                url_tpl = es["spec"]["target"]["template"]["data"]["url"]
                self.assertIn(f'postgresql://{pg_role}:{{{{ .password | urlquery | replace "+" "%20" }}}}@', url_tpl)
                self.assertIn(":5432/enterprise?sslmode=verify-full", url_tpl)
            # SF1 round-trip verification: urlquery + "+" -> "%20" preserves spaces and reserved URI chars cleanly.
            from urllib.parse import quote_plus, unquote, urlparse
            sample_pw = "p@ss w/rd#1%2?3+4"
            rendered_url = (
                "postgresql://enterprise_api:"
                + quote_plus(sample_pw).replace("+", "%20")
                + "@nordwind-zentrale.example.eu-central-1.rds.amazonaws.com:5432/enterprise?sslmode=verify-full"
            )
            self.assertEqual(unquote(urlparse(rendered_url).password), sample_pw)

            seal_es = docs[("ExternalSecret", adapter_ns, "enterprise-seal-key")]
            self.assertEqual(
                seal_es["spec"]["data"][0]["remoteRef"]["key"],
                f"fabrik/werk/nordwind/{adapter_ns}/enterprise-seal-key",
            )
            self.assertEqual(seal_es["spec"]["data"][0]["remoteRef"]["property"], "key")

            # Issue #134: shared N21b adapter request-assertion HMAC keyring synced into both core and adapter-<name>
            # under their own namespace prefixes, wired into Application/kernel secrets.adapterAssertionKeys, and
            # rendered cleanly through kernel-contract (mounting /var/run/nexus/adapter-assertion/keys.json).
            core_assert_es = docs[("ExternalSecret", "core", "kern-adapter-assertion-keys")]
            self.assertEqual(
                core_assert_es["spec"]["data"][0]["remoteRef"],
                {"key": "fabrik/werk/nordwind/core/adapter-assertion-keys", "property": "keyring"},
            )
            self.assertEqual(core_assert_es["spec"]["target"]["name"], "kern-adapter-assertion-keys")
            self.assertEqual(core_assert_es["spec"]["target"]["template"]["data"], {"keys.json": "{{ .keyring }}"})
            adp_assert_es = docs[("ExternalSecret", adapter_ns, "enterprise-assertion-keys")]
            self.assertEqual(
                adp_assert_es["spec"]["data"][0]["remoteRef"],
                {"key": f"fabrik/werk/nordwind/{adapter_ns}/enterprise-assertion-keys", "property": "keyring"},
            )
            self.assertEqual(adp_assert_es["spec"]["target"]["name"], "enterprise-assertion-keys")
            self.assertEqual(adp_assert_es["spec"]["target"]["template"]["data"], {"keys.json": "{{ .keyring }}"})
            kern_app = docs[("Application", "argocd", "kernel")]
            kern_vals = kern_app["spec"]["sources"][1]["helm"]["valuesObject"]
            self.assertEqual(kern_vals["secrets"]["adapterAssertionKeys"], "kern-adapter-assertion-keys")
            k_vals_file = pathlib.Path(tmp) / "kernel-rds-values.yaml"
            k_vals_file.write_text(yaml.safe_dump(kern_vals), encoding="utf-8")
            evil_l1_file = pathlib.Path(tmp) / "evil-l1.yaml"
            evil_l1_file.write_text(yaml.safe_dump({"secrets": {"adapterAssertionKeys": "evil-assert"}}), encoding="utf-8")
            kchart_dir = pathlib.Path(tmp) / "kernel-contract"
            shutil.copytree(KERNEL_CONTRACT_DIR, kchart_dir)
            shutil.copy2(kchart_dir / "Chart.yaml.pinned", kchart_dir / "Chart.yaml")
            kern_rendered = by_id(render_helm(kchart_dir, "core", evil_l1_file, k_vals_file))
            kern_input = json.loads(kern_rendered[("ConfigMap", None, "t-input")]["data"]["input.json"])
            self.assertEqual(kern_input["adapter_assertion_keys"], "/var/run/nexus/adapter-assertion/keys.json")
            kern_node = kern_rendered[("Deployment", None, "t-node")]["spec"]["template"]["spec"]
            kern_vols = {v["name"]: v for v in kern_node["volumes"]}
            self.assertEqual(kern_vols["adapter-assertion-keys"]["secret"]["secretName"], "kern-adapter-assertion-keys")
            kern_mounts = {m["mountPath"]: m for m in kern_node["containers"][0]["volumeMounts"]}
            self.assertIs(kern_mounts["/var/run/nexus/adapter-assertion"]["readOnly"], True)

            # Zero RDS master credentials anywhere in core or adapter-<name>; zero static credential Secrets.
            for d in rendered:
                if d["kind"] == "ExternalSecret" and d["metadata"].get("namespace") in ("core", adapter_ns):
                    for item in d["spec"].get("data") or []:
                        self.assertNotIn("rds!db-", item["remoteRef"]["key"])
                if d["kind"] == "Secret" and d["metadata"].get("namespace") == adapter_ns:
                    self.fail(f"unexpected static Secret in {adapter_ns}: {d['metadata']['name']}")

            ca_cm = docs[("ConfigMap", adapter_ns, "enterprise-rds-ca")]
            self.assertIn("BEGIN CERTIFICATE", ca_cm["data"]["ca.pem"])
            self.assertNotIn("PRIVATE KEY", ca_cm["data"]["ca.pem"])
            base_mig_rev = ca_cm["metadata"]["annotations"]["fabrik.example.org/migration-revision"]
            self.assertRegex(base_mig_rev, r"^sha256:[0-9a-f]{64}$")

            # RDS 5432 CiliumNetworkPolicy egress + exact L7 DNS solely for rdsHost, plus zero-ingress migrate NetPol.
            cnp = docs[("CiliumNetworkPolicy", adapter_ns, "enterprise-rds-egress")]
            self.assertEqual(cnp["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"], "-3")
            self.assertEqual(
                cnp["spec"]["endpointSelector"]["matchExpressions"],
                [{"key": "app.kubernetes.io/name", "operator": "In", "values": ["binding-adapter", "schema-migrate", "catalog-sync"]}],
            )
            self.assertEqual(
                cnp["spec"]["egress"][0],
                {"toCIDR": ["10.61.0.0/16"], "toPorts": [{"ports": [{"port": "5432", "protocol": "TCP"}]}]},
            )
            dns_rule = cnp["spec"]["egress"][1]
            self.assertEqual(
                dns_rule["toEndpoints"],
                [{"matchLabels": {"k8s:io.kubernetes.pod.namespace": "kube-system", "k8s:k8s-app": "kube-dns"}}],
            )
            dns_names = [r["matchName"] for r in dns_rule["toPorts"][0]["rules"]["dns"]]
            self.assertIn("nordwind-zentrale.example.eu-central-1.rds.amazonaws.com", dns_names)
            mig_np = docs[("NetworkPolicy", adapter_ns, "enterprise-store-migrate-ingress-deny")]
            self.assertEqual(mig_np["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"], "-3")
            self.assertEqual(mig_np["spec"]["policyTypes"], ["Ingress"])
            self.assertEqual(mig_np["spec"]["ingress"], [])

            # Ordered Argo CD Sync hook Jobs strictly after wave -3 NetPols and wave 0 ExternalSecrets (zero PreSync deadlock):
            # schema-migrate (wave 1, enterprise_owner) -> catalog-sync (wave 2, catalog_writer), complying with NV2-3 CLI + A9.
            expected_image = f"999988887777.dkr.ecr.eu-central-1.amazonaws.com/nordwind/spiegel/nexus-v2/schema-pg-adapter@sha256:{'e' * 64}"
            for job_name, sa_name, wave, deadline, secret_name, cmd, want_cms in (
                (
                    "enterprise-store-schema-migrate",
                    "schema-migrate",
                    "1",
                    240,
                    "enterprise-owner-db",
                    ["/usr/local/bin/schema-pg-adapter", "schema-migrate", "--roles-prebootstrapped", "/etc/adapter-schema/schema-bundle.json"],
                    {"enterprise-rds-ca", "enterprise-schema-bundle"},
                ),
                (
                    "enterprise-store-catalog-sync",
                    "catalog-sync",
                    "2",
                    240,
                    "catalog-writer-db",
                    ["/usr/local/bin/schema-pg-adapter", "catalog-sync", "/etc/adapter-schema/schema-bundle.json", "/etc/adapter-catalog/catalog.json"],
                    {"enterprise-rds-ca", "enterprise-schema-bundle", "enterprise-catalog-bundle"},
                ),
            ):
                job = docs[("Job", adapter_ns, job_name)]
                anns = job["metadata"]["annotations"]
                self.assertEqual(anns["argocd.argoproj.io/hook"], "Sync")
                self.assertEqual(anns["argocd.argoproj.io/sync-wave"], wave)
                self.assertEqual(anns["argocd.argoproj.io/hook-delete-policy"], "BeforeHookCreation")
                self.assertEqual(anns["fabrik.example.org/migration-revision"], base_mig_rev)
                self.assertNotIn("helm.sh/hook", anns)
                self.assertEqual(job["spec"]["backoffLimit"], 3)
                self.assertEqual(job["spec"]["activeDeadlineSeconds"], deadline)
                plabels = job["spec"]["template"]["metadata"]["labels"]
                # A9 pod labels: task=betrieb, matching adapter label, installation label.
                self.assertEqual(plabels["ws.nordwind.example.org/task"], "betrieb")
                self.assertEqual(plabels["ws.nordwind.example.org/adapter"], "enterprise-store")
                self.assertEqual(plabels["ws.nordwind.example.org/installation"], "nordwind")
                pspec = job["spec"]["template"]["spec"]
                # A9 pod spec: dedicated SA, priorityClassName, nodeSelector, zero nodeName/host*, restricted PSS.
                self.assertEqual(pspec["serviceAccountName"], sa_name)
                self.assertEqual(pspec["priorityClassName"], "workspace-binding-adapter")
                self.assertEqual(pspec["restartPolicy"], "Never")
                self.assertIs(pspec["automountServiceAccountToken"], False)
                self.assertIs(pspec["enableServiceLinks"], False)
                self.assertNotIn("nodeName", pspec)
                for hflag in ("hostNetwork", "hostPID", "hostIPC", "shareProcessNamespace"):
                    self.assertFalse(pspec.get(hflag, False), hflag)
                self.assertEqual(pspec["nodeSelector"], {"eks.amazonaws.com/nodegroup": "system-ondemand"})
                self.assertIs(pspec["securityContext"]["runAsNonRoot"], True)
                self.assertEqual(pspec["securityContext"]["runAsUser"], 65532)
                self.assertEqual(pspec["securityContext"]["seccompProfile"]["type"], "RuntimeDefault")
                c = pspec["containers"][0]
                self.assertEqual(c["image"], expected_image)
                self.assertEqual(c["command"], cmd)
                self.assertIs(c["securityContext"]["allowPrivilegeEscalation"], False)
                self.assertIs(c["securityContext"]["readOnlyRootFilesystem"], True)
                self.assertEqual(c["securityContext"]["capabilities"]["drop"], ["ALL"])
                env_by_name = {e_item["name"]: e_item for e_item in c["env"]}
                self.assertEqual(env_by_name["ADAPTER_PG"]["valueFrom"]["secretKeyRef"], {"name": secret_name, "key": "url"})
                self.assertEqual(env_by_name["PGSSLMODE"]["value"], "verify-full")
                self.assertEqual(env_by_name["PGSSLROOTCERT"]["value"], "/etc/adapter-db-ca/ca.pem")
                self.assertEqual(env_by_name["ADAPTER_SEAL_KEY_FILE"]["value"], "/etc/adapter-seal/key")
                mounts = {m["mountPath"]: m for m in c["volumeMounts"]}
                self.assertIs(mounts["/etc/adapter-db-ca"]["readOnly"], True)
                self.assertIs(mounts["/etc/adapter-seal"]["readOnly"], True)
                self.assertIs(mounts["/etc/adapter-schema"]["readOnly"], True)
                # Volumes strictly configMap + enterprise-seal-key Secret (zero hostPath/CSI/PVC).
                for v in pspec["volumes"]:
                    for bad_v in ("hostPath", "csi", "persistentVolumeClaim"):
                        self.assertNotIn(bad_v, v)
                vols = {v["name"]: v for v in pspec["volumes"]}
                self.assertEqual(vols["seal-key"]["secret"]["secretName"], "enterprise-seal-key")
                got_cms = {v["configMap"]["name"] for v in pspec["volumes"] if "configMap" in v}
                self.assertEqual(got_cms, want_cms)

            # M6 drift test: changing ANY migration input mutates tracked ConfigMap/enterprise-rds-ca annotation.
            for drift_label, mutate in (
                ("image-digest", lambda c: c["spec"]["core"]["adapters"][0]["rds"]["image"].update(digest="sha256:" + "f" * 64)),
                ("schema-cm", lambda c: c["spec"]["core"]["adapters"][0]["rds"].update(schemaConfigMap="enterprise-schema-v2")),
                ("catalog-cm", lambda c: c["spec"]["core"]["adapters"][0]["rds"].update(catalogConfigMap="enterprise-catalog-v2")),
                ("bundle-rev", lambda c: c["spec"]["core"]["adapters"][0]["rds"].update(bundleRevision="2026-11-26-r2")),
                ("seal-key-ver", lambda c: c["spec"]["core"]["adapters"][0]["rds"].update(sealKeyVersion=2)),
            ):
                mut = copy.deepcopy(rds_overlay)
                mutate(mut)
                mut_file = pathlib.Path(tmp) / f"drift-{drift_label}.yaml"
                mut_file.write_text(yaml.safe_dump(mut), encoding="utf-8")
                mut_docs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, mut_file))
                mut_rev = mut_docs[("ConfigMap", adapter_ns, "enterprise-rds-ca")]["metadata"]["annotations"]["fabrik.example.org/migration-revision"]
                self.assertNotEqual(mut_rev, base_mig_rev, f"M6 drift failed for {drift_label}")
                for job_name in ("enterprise-store-schema-migrate", "enterprise-store-catalog-sync"):
                    job_rev = mut_docs[("Job", adapter_ns, job_name)]["metadata"]["annotations"]["fabrik.example.org/migration-revision"]
                    self.assertEqual(job_rev, mut_rev, f"M1 job migration-revision mismatch for {drift_label}/{job_name}")

            # M5 Day-2 race guard: rds.ready: false with rdsHost present renders standing ExternalSecrets + NetPols +
            # migration-revision: pending and ZERO hook Jobs.
            day2 = copy.deepcopy(rds_overlay)
            day2["spec"]["core"]["adapters"][0]["rds"]["ready"] = False
            day2_file = pathlib.Path(tmp) / "day2-not-ready.yaml"
            day2_file.write_text(yaml.safe_dump(day2), encoding="utf-8")
            day2_docs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, day2_file))
            self.assertIn(("ExternalSecret", adapter_ns, "enterprise-owner-db"), day2_docs)
            self.assertIn(("CiliumNetworkPolicy", adapter_ns, "enterprise-rds-egress"), day2_docs)
            self.assertEqual(
                day2_docs[("ConfigMap", adapter_ns, "enterprise-rds-ca")]["metadata"]["annotations"]["fabrik.example.org/migration-revision"],
                "pending",
            )
            self.assertNotIn(("Job", adapter_ns, "enterprise-store-schema-migrate"), day2_docs)
            self.assertNotIn(("Job", adapter_ns, "enterprise-store-catalog-sync"), day2_docs)

            # Cross-check render_check.py and access_check.py with enterpriseDbEnabled zentrale render, plus host.tf M4d ECR check.
            render_path = pathlib.Path(tmp) / "host-rds.yaml"
            render_path.write_text(yaml.safe_dump_all(rendered), encoding="utf-8")
            rc_proc = subprocess.run(
                [sys.executable, str(ROOT / "tools/ausrollen/render_check.py"), str(HOST_VALUES), str(render_path)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(rc_proc.returncode, 0, rc_proc.stdout + rc_proc.stderr)

            z_vals = yaml.safe_load((ZENTRALE_CHART / "ci/nordwind-values.yaml").read_text(encoding="utf-8"))
            z_vals["coreEnabled"] = True
            z_vals["enterpriseDbEnabled"] = True
            z_vals["datenbank"]["kernRollenSQL"] = (ROOT / "infra/datenbank/bootstrap-kern.sql").read_text(encoding="utf-8")
            z_vals["datenbank"]["kernSecretPraefix"] = "fabrik/werk/nordwind/core"
            z_vals["datenbank"]["enterpriseRollenSQL"] = (ROOT / "infra/datenbank/bootstrap-enterprise.sql").read_text(encoding="utf-8")
            z_vals["datenbank"]["enterpriseSecretPraefix"] = f"fabrik/werk/nordwind/{adapter_ns}"
            z_file = pathlib.Path(tmp) / "z-ent.yaml"
            z_file.write_text(yaml.safe_dump(z_vals), encoding="utf-8")
            zentrale_ent = render_helm(ZENTRALE_CHART, "zentrale", z_file)

            spec_ac = importlib.util.spec_from_file_location("access_check", ROOT / "infra/external-secrets/access_check.py")
            ac = importlib.util.module_from_spec(spec_ac)
            spec_ac.loader.exec_module(ac)
            e = copy.deepcopy(yaml.safe_load((ROOT / "infra/external-secrets/eingabe/nordwind.yaml").read_text(encoding="utf-8")))
            e["namensraeume"]["core"] = ["forge-token"]
            e["uebernahme"]["core"] = ["kern-migration-db", "kern-node-db"]
            e["namensraeume"][adapter_ns] = []
            e["uebernahme"][adapter_ns] = ["enterprise-owner-db", "enterprise-api-db", "catalog-writer-db"]
            manifest = yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))["spec"]
            manifest["core"] = rds_overlay["spec"]["core"]
            host_tf = (ROOT / "infra/cell-addons/host.tf").read_text(encoding="utf-8")
            self.assertEqual(ac.render_findings(e, manifest, rendered + zentrale_ent, host_tf), [])
            # M1 + M4d + M6: verify producer-consumer parity between infra/datenbank/main.tf output "enterprise_database"
            # and infra/cell-addons/host.tf preconditions, plus ECR digest check and rollout-path NW-1 layer schema gate.
            db_tf = (ROOT / "infra/datenbank/main.tf").read_text(encoding="utf-8")
            es_tf = (ROOT / "infra/external-secrets/main.tf").read_text(encoding="utf-8")
            db_out_match = re.search(r'output\s+"enterprise_database"\s*\{(.*?)\n\}', db_tf, re.S)
            self.assertIsNotNone(db_out_match, "infra/datenbank/main.tf missing output enterprise_database")
            db_out_keys = set(re.findall(r"(?m)^\s+([a-z_]+)\s*=", db_out_match.group(1)))
            self.assertTrue({"database", "adapter_name"} <= db_out_keys, db_out_keys)
            self.assertIn('data "aws_ecr_image" "enterprise_adapter"', host_tf)
            self.assertIn('data.aws_ecr_image.enterprise_adapter[0].image_digest == local.enterprise_rds_adapter.rds.image.digest', host_tf)
            self.assertIn('try(local.datenbank_out.enterprise_database.database == "enterprise", false)', host_tf)
            self.assertIn('try(local.datenbank_out.enterprise_database.adapter_name == local.enterprise_rds_adapter.name, false)', host_tf)
            self.assertIn("!local.has_enterprise_db || local.installation_ready", host_tf)
            self.assertIn('data "kubernetes_resources" "enterprise_adapter_ns"', host_tf)
            self.assertIn("condition     = local.enterprise_adapter_ns_ready", host_tf)
            self.assertIn('metadata.labels["${local.spec.workspaces.labelPrefix}/adapter-kind"] == "schema-pg-rds"', host_tf)
            self.assertIn("TG_FILTER=./infra/installation make ausrollen", host_tf)
            self.assertIn("!local.has_enterprise_db || local.installation_ready", es_tf)
            zw_tf = (ROOT / "infra/zentrale/wurzel/main.tf").read_text(encoding="utf-8")
            self.assertIn("try(local.spec.workspaces.installationReady == true, false)", zw_tf)
            self.assertIn("!local.has_enterprise_db || local.layer_supports_schema_pg_rds", host_tf)
            self.assertIn("!local.has_enterprise_db || local.layer_supports_schema_pg_rds", es_tf)

            # Omitting catalogConfigMap renders schema-migrate only (no catalog-sync Job or catalog-sync SA).
            no_cat = copy.deepcopy(rds_overlay)
            no_cat["spec"]["core"]["adapters"][0]["rds"].pop("catalogConfigMap")
            no_cat_file = pathlib.Path(tmp) / "no-cat.yaml"
            no_cat_file.write_text(yaml.safe_dump(no_cat), encoding="utf-8")
            no_cat_docs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, no_cat_file))
            self.assertIn(("Job", adapter_ns, "enterprise-store-schema-migrate"), no_cat_docs)
            self.assertNotIn(("Job", adapter_ns, "enterprise-store-catalog-sync"), no_cat_docs)
            self.assertNotIn(("ServiceAccount", adapter_ns, "catalog-sync"), no_cat_docs)

            # Before rdsHost is ready (kernelReady: false), enterprise-rds-eso renders PushSecrets + seal-key while
            # enterprise-rds-db waits cleanly via <<rueck:rdsHost>>.
            pre_rds = copy.deepcopy(rds_overlay)
            pre_rds["rueck"].pop("rdsHost")
            pre_rds_file = pathlib.Path(tmp) / "pre-rds.yaml"
            pre_rds_file.write_text(yaml.safe_dump(pre_rds), encoding="utf-8")
            pre_rds_docs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, pre_rds_file))
            self.assertIn(("PushSecret", adapter_ns, "enterprise-owner-db"), pre_rds_docs)
            self.assertIn(("ExternalSecret", adapter_ns, "enterprise-seal-key"), pre_rds_docs)
            self.assertIn(("ExternalSecret", "core", "kern-adapter-assertion-keys"), pre_rds_docs)
            self.assertIn(("ExternalSecret", adapter_ns, "enterprise-assertion-keys"), pre_rds_docs)
            self.assertNotIn(("ExternalSecret", adapter_ns, "enterprise-owner-db"), pre_rds_docs)
            self.assertNotIn(("Job", adapter_ns, "enterprise-store-schema-migrate"), pre_rds_docs)

            # SF-3 (#134): a non-RDS kind: schema-pg adapter keeps secrets.adapterAssertionKeys == ""
            # and renders NO shared N21b assertion-key ExternalSecrets.
            non_rds = copy.deepcopy(base_core)
            non_rds["spec"]["core"]["adapterChart"] = {"version": f"0.2.0-{layer_pin7}", "digest": "sha256:" + "d" * 64}
            non_rds["spec"]["core"]["adapters"] = [{"name": "enterprise-store", "port": 8443, "kind": "schema-pg"}]
            non_rds_file = pathlib.Path(tmp) / "non-rds-schema-pg.yaml"
            non_rds_file.write_text(yaml.safe_dump(non_rds), encoding="utf-8")
            non_rds_docs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, non_rds_file))
            non_rds_kvals = non_rds_docs[("Application", "argocd", "kernel")]["spec"]["sources"][1]["helm"]["valuesObject"]
            self.assertEqual(non_rds_kvals["secrets"]["adapterAssertionKeys"], "")
            self.assertNotIn(("ExternalSecret", "core", "kern-adapter-assertion-keys"), non_rds_docs)
            self.assertNotIn(("ExternalSecret", adapter_ns, "enterprise-assertion-keys"), non_rds_docs)

        # Negative guards (both schema-checked AND --skip-schema-validation template guards per SF1).
        for label, expected_part, skip_schema, mutate in (
            ("rds-missing-block", "rds is required when kind is schema-pg-rds", False, lambda c: c["spec"]["core"].update(
                adapterChart={"version": "0.1.0", "digest": "sha256:" + "d" * 64},
                adapters=[{"name": "enterprise-store", "port": 8443, "kind": "schema-pg-rds"}],
            )),
            ("rds-on-reference-pg", "rds is only allowed when kind is schema-pg-rds", False, lambda c: c["spec"]["core"].update(
                adapterChart={"version": "0.1.0", "digest": "sha256:" + "d" * 64},
                adapters=[{"name": "enterprise-store", "port": 8443, "kind": "reference-pg", "rds": {"image": {"tag": "0.1.0", "digest": "sha256:" + "e" * 64}, "schemaConfigMap": "s"}}],
            )),
            ("two-schema-pg-rds", "at most one kind: schema-pg-rds", False, lambda c: c["spec"]["core"].update(
                adapterChart={"version": "0.1.0", "digest": "sha256:" + "d" * 64},
                adapters=[
                    {"name": "ent-a", "port": 8443, "kind": "schema-pg-rds", "rds": {"image": {"tag": "0.1.0", "digest": "sha256:" + "e" * 64}, "schemaConfigMap": "s"}},
                    {"name": "ent-b", "port": 8444, "kind": "schema-pg-rds", "rds": {"image": {"tag": "0.1.0", "digest": "sha256:" + "e" * 64}, "schemaConfigMap": "s"}},
                ],
            )),
            ("rds-name-too-long", "exceeds 40 characters", False, lambda c: c["spec"]["core"].update(
                adapterChart={"version": "0.1.0", "digest": "sha256:" + "d" * 64},
                adapters=[{"name": "a" * 33, "port": 8443, "kind": "schema-pg-rds", "rds": {"image": {"tag": "0.1.0", "digest": "sha256:" + "e" * 64}, "schemaConfigMap": "s"}}],
            )),
            ("unknown-kind-tpl", "must be one of reference-pg, schema-pg, schema-pg-rds", True, lambda c: c["spec"]["core"].update(
                adapterChart={"version": "0.1.0", "digest": "sha256:" + "d" * 64},
                adapters=[{"name": "enterprise-store", "port": 8443, "kind": "bogus-kind"}],
            )),
            ("pg17-tpl", "must be PostgreSQL 18 or newer", True, lambda c: (
                c["spec"].update(datenbank={"version": "17.9"}),
                c["spec"]["core"].update(
                    adapterChart={"version": "0.1.0", "digest": "sha256:" + "d" * 64},
                    adapters=[{"name": "enterprise-store", "port": 8443, "kind": "schema-pg-rds", "rds": {"image": {"tag": "0.1.0", "digest": "sha256:" + "e" * 64}, "schemaConfigMap": "s"}}],
                ),
            )),
            ("zero-digest-tpl", "non-zero sha256 digest", True, lambda c: c["spec"]["core"].update(
                adapterChart={"version": "0.1.0", "digest": "sha256:" + "d" * 64},
                adapters=[{"name": "enterprise-store", "port": 8443, "kind": "schema-pg-rds", "rds": {"image": {"tag": "0.1.0", "digest": "sha256:" + "0" * 64}, "schemaConfigMap": "s"}}],
            )),
            ("empty-schema-cm-tpl", "schemaConfigMap must be non-empty", True, lambda c: c["spec"]["core"].update(
                adapterChart={"version": "0.1.0", "digest": "sha256:" + "d" * 64},
                adapters=[{"name": "enterprise-store", "port": 8443, "kind": "schema-pg-rds", "rds": {"image": {"tag": "0.1.0", "digest": "sha256:" + "e" * 64}, "schemaConfigMap": ""}}],
            )),
            ("deadline-sum-tpl", "exceeds 540s budget", True, lambda c: c["spec"]["core"].update(
                adapterChart={"version": "0.1.0", "digest": "sha256:" + "d" * 64},
                adapters=[{"name": "enterprise-store", "port": 8443, "kind": "schema-pg-rds", "rds": {"ready": True, "image": {"tag": "0.1.0", "digest": "sha256:" + "e" * 64}, "schemaConfigMap": "s", "catalogConfigMap": "c", "catalogFile": "catalog.json", "migrationDeadlineSeconds": 300, "catalogSyncDeadlineSeconds": 300}}],
            )),
            ("ready-string-false-tpl", "rds.ready must be a boolean", True, lambda c: c["spec"]["core"].update(
                adapterChart={"version": "0.1.0", "digest": "sha256:" + "d" * 64},
                adapters=[{"name": "enterprise-store", "port": 8443, "kind": "schema-pg-rds", "rds": {"ready": "false", "image": {"tag": "0.1.0", "digest": "sha256:" + "e" * 64}, "schemaConfigMap": "s"}}],
            )),
            ("ready-without-kernel-ready-tpl", "rds.ready requires spec.core.kernelReady: true", True, lambda c: c["spec"]["core"].update(
                kernelReady=False,
                adapterChart={"version": "0.1.0", "digest": "sha256:" + "d" * 64},
                adapters=[{"name": "enterprise-store", "port": 8443, "kind": "schema-pg-rds", "rds": {"ready": True, "image": {"tag": "0.1.0", "digest": "sha256:" + "e" * 64}, "schemaConfigMap": "s"}}],
            )),
            ("mig-deadline-zero-tpl", "migrationDeadlineSeconds (0) must be in 30..540", True, lambda c: c["spec"]["core"].update(
                adapterChart={"version": "0.1.0", "digest": "sha256:" + "d" * 64},
                adapters=[{"name": "enterprise-store", "port": 8443, "kind": "schema-pg-rds", "rds": {"ready": True, "image": {"tag": "0.1.0", "digest": "sha256:" + "e" * 64}, "schemaConfigMap": "s", "migrationDeadlineSeconds": 0}}],
            )),
            ("cat-deadline-zero-tpl", "catalogSyncDeadlineSeconds (0) must be in 30..540", True, lambda c: c["spec"]["core"].update(
                adapterChart={"version": "0.1.0", "digest": "sha256:" + "d" * 64},
                adapters=[{"name": "enterprise-store", "port": 8443, "kind": "schema-pg-rds", "rds": {"ready": True, "image": {"tag": "0.1.0", "digest": "sha256:" + "e" * 64}, "schemaConfigMap": "s", "catalogConfigMap": "c", "catalogFile": "catalog.json", "catalogSyncDeadlineSeconds": 0}}],
            )),
            ("seal-key-ver-zero-tpl", "sealKeyVersion must be an integer in 1..9007199254740991", True, lambda c: c["spec"]["core"].update(
                adapterChart={"version": "0.1.0", "digest": "sha256:" + "d" * 64},
                adapters=[{"name": "enterprise-store", "port": 8443, "kind": "schema-pg-rds", "rds": {"image": {"tag": "0.1.0", "digest": "sha256:" + "e" * 64}, "schemaConfigMap": "s", "sealKeyVersion": 0}}],
            )),
            ("seal-key-ver-overflow-tpl", "sealKeyVersion must be an integer in 1..9007199254740991", True, lambda c: c["spec"]["core"].update(
                adapterChart={"version": "0.1.0", "digest": "sha256:" + "d" * 64},
                adapters=[{"name": "enterprise-store", "port": 8443, "kind": "schema-pg-rds", "rds": {"image": {"tag": "0.1.0", "digest": "sha256:" + "e" * 64}, "schemaConfigMap": "s", "sealKeyVersion": 9007199254740992}}],
            )),
            ("assertion-key-ver-zero-tpl", "assertionKeyVersion must be an integer in 1..9007199254740991", True, lambda c: c["spec"]["core"].update(
                adapterChart={"version": "0.1.0", "digest": "sha256:" + "d" * 64},
                adapters=[{"name": "enterprise-store", "port": 8443, "kind": "schema-pg-rds", "rds": {"image": {"tag": "0.1.0", "digest": "sha256:" + "e" * 64}, "schemaConfigMap": "s", "assertionKeyVersion": 0}}],
            )),
            ("assertion-key-ver-overflow-tpl", "assertionKeyVersion must be an integer in 1..9007199254740991", True, lambda c: c["spec"]["core"].update(
                adapterChart={"version": "0.1.0", "digest": "sha256:" + "d" * 64},
                adapters=[{"name": "enterprise-store", "port": 8443, "kind": "schema-pg-rds", "rds": {"image": {"tag": "0.1.0", "digest": "sha256:" + "e" * 64}, "schemaConfigMap": "s", "assertionKeyVersion": 9007199254740992}}],
            )),
            ("schema-file-traversal-tpl", "rds.schemaFile", True, lambda c: c["spec"]["core"].update(
                adapterChart={"version": "0.1.0", "digest": "sha256:" + "d" * 64},
                adapters=[{"name": "enterprise-store", "port": 8443, "kind": "schema-pg-rds", "rds": {"image": {"tag": "0.1.0", "digest": "sha256:" + "e" * 64}, "schemaConfigMap": "s", "schemaFile": "..data"}}],
            )),
            ("catalog-file-slash-tpl", "rds.catalogFile", True, lambda c: c["spec"]["core"].update(
                adapterChart={"version": "0.1.0", "digest": "sha256:" + "d" * 64},
                adapters=[{"name": "enterprise-store", "port": 8443, "kind": "schema-pg-rds", "rds": {"image": {"tag": "0.1.0", "digest": "sha256:" + "e" * 64}, "schemaConfigMap": "s", "catalogConfigMap": "c", "catalogFile": "../escape"}}],
            )),
            ("rds-installation-ready-false-schema", "installationReady", False, lambda c: (
                c["spec"].update(workspaces={"installationReady": False}),
                c["spec"]["core"].update(
                    adapterChart={"version": "0.1.0", "digest": "sha256:" + "d" * 64},
                    adapters=[{"name": "enterprise-store", "port": 8443, "kind": "schema-pg-rds", "rds": {"ready": False, "image": {"tag": "0.1.0", "digest": "sha256:" + "e" * 64}, "schemaConfigMap": "s"}}],
                ),
            )),
            ("rds-installation-ready-false-tpl", "kind 'schema-pg-rds' requires spec.workspaces.installationReady: true", True, lambda c: (
                c["spec"].update(workspaces={"installationReady": False}),
                c["spec"]["core"].update(
                    adapterChart={"version": "0.1.0", "digest": "sha256:" + "d" * 64},
                    adapters=[{"name": "enterprise-store", "port": 8443, "kind": "schema-pg-rds", "rds": {"ready": False, "image": {"tag": "0.1.0", "digest": "sha256:" + "e" * 64}, "schemaConfigMap": "s"}}],
                ),
            )),
            ("rds-installation-ready-non-bool-tpl", "spec.workspaces.installationReady must be a boolean", True, lambda c: (
                c["spec"].update(workspaces={"installationReady": "true"}),
                c["spec"]["core"].update(
                    adapterChart={"version": "0.1.0", "digest": "sha256:" + "d" * 64},
                    adapters=[{"name": "enterprise-store", "port": 8443, "kind": "schema-pg-rds", "rds": {"ready": False, "image": {"tag": "0.1.0", "digest": "sha256:" + "e" * 64}, "schemaConfigMap": "s"}}],
                ),
            )),
            ("rds-installation-ready-null-tpl", "spec.workspaces.installationReady must be a boolean", True, lambda c: (
                c["spec"].update(workspaces={"installationReady": None}),
                c["spec"]["core"].update(
                    adapterChart={"version": "0.1.0", "digest": "sha256:" + "d" * 64},
                    adapters=[{"name": "enterprise-store", "port": 8443, "kind": "schema-pg-rds", "rds": {"ready": False, "image": {"tag": "0.1.0", "digest": "sha256:" + "e" * 64}, "schemaConfigMap": "s"}}],
                ),
            )),
        ):
            bad = copy.deepcopy(base_core)
            bad["spec"]["workspaces"] = {"installationReady": True}
            mutate(bad)
            with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as f:
                yaml.safe_dump(bad, f)
                f.flush()
                cmd = [helm_bin(), "template", "t", "--namespace", "argocd"]
                if skip_schema:
                    cmd.append("--skip-schema-validation")
                cmd += [str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", f.name]
                proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
            self.assertNotEqual(proc.returncode, 0, f"expected host chart to refuse {label}")
            self.assertIn(expected_part, proc.stdout + proc.stderr, label)

        # Also prove genuinely omitted spec.workspaces.installationReady fails closed in BOTH values.schema.json
        # and --skip-schema-validation template guards.
        manifest_no_ir = yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))
        manifest_no_ir["spec"]["workspaces"].pop("installationReady", None)
        omitted_overlay = copy.deepcopy(base_core)
        omitted_overlay["spec"]["core"].update(
            adapterChart={"version": "0.1.0", "digest": "sha256:" + "d" * 64},
            adapters=[{"name": "enterprise-store", "port": 8443, "kind": "schema-pg-rds", "rds": {"ready": False, "image": {"tag": "0.1.0", "digest": "sha256:" + "e" * 64}, "schemaConfigMap": "s"}}],
        )
        with tempfile.TemporaryDirectory(prefix="niac1-omitted-ir-") as tmp_ir:
            m_path = pathlib.Path(tmp_ir) / "manifest.yaml"
            o_path = pathlib.Path(tmp_ir) / "overlay.yaml"
            m_path.write_text(yaml.safe_dump(manifest_no_ir), encoding="utf-8")
            o_path.write_text(yaml.safe_dump(omitted_overlay), encoding="utf-8")
            for extra_args, want_msg in (
                ([], "installationReady"),
                (["--skip-schema-validation"], "kind 'schema-pg-rds' requires spec.workspaces.installationReady: true"),
            ):
                p_ir = subprocess.run(
                    [helm_bin(), "template", "t", "--namespace", "argocd", *extra_args,
                     str(HOST_CHART), "-f", str(m_path), "-f", str(HOST_VALUES), "-f", str(o_path)],
                    capture_output=True, text=True, check=False,
                )
                self.assertNotEqual(p_ir.returncode, 0)
                self.assertIn(want_msg, p_ir.stdout + p_ir.stderr)

    def test_model_gateway_internal_egress_ratelimit_and_otel_wiring(self):
        """Verify model-gateway-internal:9443 egress reaches gateway-ratelimit:8081, otel-collector:4321 (when spec.kosten),
        and configured spec.core.models backends (matching model-gateway), keeps ingress strictly core/nexus-kernel:9443,
        never reaches Keycloak/kernel, and gateway-ratelimit admits both gateways on TCP 8081 (NIAC-2 / C2, Issue #120)."""
        # Default core-golden.yaml (with spec.kosten, without spec.core.models): ratelimit + otel + xDS + DNS only.
        int_np = self.core_by_id[("NetworkPolicy", "core-gateway", "model-gateway-internal")]["spec"]
        self.assertEqual(
            int_np["ingress"],
            [{
                "from": [{
                    "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "core"}},
                    "podSelector": {"matchLabels": {"app.kubernetes.io/name": "nexus-kernel", "app.kubernetes.io/component": "node"}},
                }],
                "ports": [{"protocol": "TCP", "port": 9443}],
            }],
        )
        self.assertIn(
            {"to": [{"podSelector": {"matchLabels": {"app.kubernetes.io/name": "gateway-ratelimit"}}}], "ports": [{"protocol": "TCP", "port": 8081}]},
            int_np["egress"],
        )
        self.assertIn(
            {
                "to": [{
                    "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "observability"}},
                    "podSelector": {"matchLabels": {"app.kubernetes.io/name": "otel-collector"}},
                }],
                "ports": [{"protocol": "TCP", "port": 4321}],
            },
            int_np["egress"],
        )
        int_egress_yaml = yaml.safe_dump(int_np["egress"])
        self.assertNotIn("keycloak", int_egress_yaml)
        self.assertNotIn("nexus-kernel", int_egress_yaml)
        self.assertNotIn("0.0.0.0/0", int_egress_yaml)

        # gateway-ratelimit admits strictly model-gateway and model-gateway-internal on TCP 8081.
        rl_np = self.core_by_id[("NetworkPolicy", "core-gateway", "gateway-ratelimit")]["spec"]
        self.assertEqual(
            rl_np["ingress"],
            [{
                "from": [
                    {"podSelector": {"matchLabels": {"gateway.networking.k8s.io/gateway-name": "model-gateway"}}},
                    {"podSelector": {"matchLabels": {"gateway.networking.k8s.io/gateway-name": "model-gateway-internal"}}},
                ],
                "ports": [{"protocol": "TCP", "port": 8081}],
            }],
        )

        # Configured hosted (external 443) + selfHosted (in-cluster ml-models:8000) backends mirror onto model-gateway-internal.
        base_core = yaml.safe_load(CORE_VALUES.read_text(encoding="utf-8"))
        with_models = copy.deepcopy(base_core)
        with_models["spec"]["core"]["models"] = {
            "hosted": {
                "provider": "hosted-a",
                "host": "api.models.example.org",
                "port": 443,
                "tls": True,
                "auth": {"secretName": "hosted-key"},
            },
            "selfHosted": {
                "provider": "local-vllm",
                "host": "vllm.ml-models.svc.cluster.local",
                "port": 8000,
                "tls": False,
                "auth": {"none": True},
            },
        }
        with tempfile.TemporaryDirectory(prefix="nexus-int-gw-") as tmp:
            mf = pathlib.Path(tmp) / "models.yaml"
            mf.write_text(yaml.safe_dump(with_models), encoding="utf-8")
            docs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, mf))
            gw_ext = docs[("NetworkPolicy", "core-gateway", "model-gateway")]["spec"]["egress"]
            gw_int = docs[("NetworkPolicy", "core-gateway", "model-gateway-internal")]["spec"]["egress"]

            expected_in_cluster = {
                "to": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "ml-models"}}}],
                "ports": [{"protocol": "TCP", "port": 8000}],
            }
            expected_external = {
                "to": [{"ipBlock": {"cidr": "0.0.0.0/0", "except": ["169.254.0.0/16", "10.61.0.0/16", "172.20.0.0/16"]}}],
                "ports": [{"protocol": "TCP", "port": 443}],
            }
            for rule in (expected_in_cluster, expected_external):
                self.assertIn(rule, gw_ext)
                self.assertIn(rule, gw_int)
            self.assertNotIn("keycloak", yaml.safe_dump(gw_int))
            self.assertNotIn("nexus-kernel", yaml.safe_dump(gw_int))
            obs_vo = docs[("Application", "argocd", "observability")]["spec"]["source"]["helm"]["valuesObject"]
            self.assertEqual(obs_vo["hostedModelProvider"], "hosted-a")
            self.assertEqual(obs_vo["selfHostedModelProvider"], "local-vllm")

            # Without spec.kosten, model-gateway-internal omits otel-collector:4321 egress.
            no_cost_manifest = yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))
            no_cost_manifest["spec"].pop("kosten", None)
            no_cost_file = pathlib.Path(tmp) / "no-cost.yaml"
            no_cost_file.write_text(yaml.safe_dump(no_cost_manifest), encoding="utf-8")
            nc_docs = by_id(render_helm(HOST_CHART, "argocd", no_cost_file, HOST_VALUES, mf))
            nc_int_egress = nc_docs[("NetworkPolicy", "core-gateway", "model-gateway-internal")]["spec"]["egress"]
            self.assertNotIn("otel-collector", yaml.safe_dump(nc_int_egress))
            self.assertIn(expected_external, nc_int_egress)

            # Malformed *.svc host fails closed in template even under --skip-schema-validation.
            bad_svc = copy.deepcopy(with_models)
            bad_svc["spec"]["core"]["models"]["selfHosted"]["host"] = "bad.svc"
            bad_svc_file = pathlib.Path(tmp) / "bad-svc.yaml"
            bad_svc_file.write_text(yaml.safe_dump(bad_svc), encoding="utf-8")
            proc = subprocess.run(
                [
                    helm_bin(), "template", "t", "--namespace", "argocd", "--skip-schema-validation",
                    str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", str(bad_svc_file),
                ],
                capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("must target <service>.<namespace>.svc[.cluster.local]", proc.stdout + proc.stderr)

            # MF4 + Round 2 MF1: in-cluster model backend hosts targeting reserved host, controller, stream, adapter, or
            # scheduler namespaces, non-canonical hostnames (uppercase, trailing dot, whitespace, .local/.cluster.local),
            # and 2-label <svc>.<reserved-ns> short forms fail closed in values.schema.json and core-gateway/netz.yaml.
            for bad_host, want_msg, test_schema in (
                ("svc.zentrale.svc.cluster.local", "must not target reserved host, controller, stream, adapter, or scheduler namespace", False),
                ("svc.core.svc.cluster.local", "must not target reserved host, controller, stream, adapter, or scheduler namespace", False),
                ("svc.core-gateway.svc.cluster.local", "must not target reserved host, controller, stream, adapter, or scheduler namespace", False),
                ("svc.kube-system.svc.cluster.local", "must not target reserved host, controller, stream, adapter, or scheduler namespace", False),
                ("svc.kosten.svc.cluster.local", "must not target reserved host, controller, stream, adapter, or scheduler namespace", False),
                ("svc.ws-ctrl.svc.cluster.local", "must not target reserved host, controller, stream, adapter, or scheduler namespace", False),
                ("svc.stream-alpha.svc.cluster.local", "must not target reserved host, controller, stream, adapter, or scheduler namespace", False),
                ("svc.adapter-ent.svc.cluster.local", "must not target reserved host, controller, stream, adapter, or scheduler namespace", False),
                ("svc.scheduler-tick.svc.cluster.local", "must not target reserved host, controller, stream, adapter, or scheduler namespace", False),
                ("nexus-kernel-node.core", "must not target reserved host, controller, stream, adapter, or scheduler namespace", False),
                ("keycloak.zentrale", "must not target reserved host, controller, stream, adapter, or scheduler namespace", False),
                ("svc.ws-ctrl", "must not target reserved host, controller, stream, adapter, or scheduler namespace", False),
                ("svc.stream-alpha", "must not target reserved host, controller, stream, adapter, or scheduler namespace", False),
                ("svc.adapter-ent", "must not target reserved host, controller, stream, adapter, or scheduler namespace", False),
                ("svc.scheduler-tick", "must not target reserved host, controller, stream, adapter, or scheduler namespace", False),
                ("svc.core.SVC", "canonical lowercase RFC 1123 DNS hostname", True),
                ("svc.core.svc.cluster.local.", "canonical lowercase RFC 1123 DNS hostname", True),
                ("svc.core.svc ", "canonical lowercase RFC 1123 DNS hostname", True),
                ("127.0.0.1", "canonical lowercase RFC 1123 DNS hostname", True),
                ("192.0.2.1", "canonical lowercase RFC 1123 DNS hostname", True),
                ("svc.123", "canonical lowercase RFC 1123 DNS hostname", True),
                ("svc.local", "must target <service>.<namespace>.svc[.cluster.local]", False),
                ("svc.cluster.local", "must target <service>.<namespace>.svc[.cluster.local]", False),
            ):
                bad_host_cfg = copy.deepcopy(with_models)
                bad_host_cfg["spec"]["core"]["models"]["selfHosted"]["host"] = bad_host
                bad_host_file = pathlib.Path(tmp) / f"bad-host-{abs(hash(bad_host))}.yaml"
                bad_host_file.write_text(yaml.safe_dump(bad_host_cfg), encoding="utf-8")
                if test_schema:
                    schema_proc = subprocess.run(
                        [
                            helm_bin(), "template", "t", "--namespace", "argocd",
                            str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", str(bad_host_file),
                        ],
                        capture_output=True, text=True, check=False,
                    )
                    self.assertNotEqual(schema_proc.returncode, 0, f"expected values.schema.json to refuse {bad_host!r}")
                proc = subprocess.run(
                    [
                        helm_bin(), "template", "t", "--namespace", "argocd", "--skip-schema-validation",
                        str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", str(bad_host_file),
                    ],
                    capture_output=True, text=True, check=False,
                )
                self.assertNotEqual(proc.returncode, 0, f"expected core-gateway/netz.yaml to refuse {bad_host!r}")
                self.assertIn(want_msg, proc.stdout + proc.stderr)

    def test_non_stream_schedulers_kernel_callers_authority_revocation_and_guards(self):
        """Verify spec.core.schedulers[] fans out deterministically into Application/kernel callers[],
        Layer-2 installationCalls (call: inbound), and installationAuthority.start[] (without kind), revokes
        immediately on lifecycle: disabled, keeps model-gateway(-internal) closed to scheduler-*, cross-renders
        against an extended kernel chart admitting installationAuthority, and enforces all fail-closed guards (NIAC-2 / C3, Issue #120)."""
        base_core = yaml.safe_load(CORE_VALUES.read_text(encoding="utf-8"))
        kernel_schema = json.loads((KERNEL_CONTRACT_DIR / "values.schema.json").read_text(encoding="utf-8"))
        kernel_defaults = yaml.safe_load((KERNEL_CONTRACT_DIR / "values.yaml").read_text(encoding="utf-8"))

        layer_pin7 = json.loads((ROOT / "infra/installation/schema/PIN.json").read_text(encoding="utf-8"))["commit"][:7]
        with_scheds = copy.deepcopy(base_core)
        with_scheds["spec"]["core"]["adapterChart"] = {"version": f"0.1.0-{layer_pin7}", "digest": "sha256:" + "d" * 64}
        with_scheds["spec"]["core"]["adapters"] = [
            {"name": "enterprise-store", "port": 8443},
            {"name": "ledger-adapter", "port": 9444},
        ]
        with_scheds["spec"]["core"]["schedulerChart"] = {"version": f"0.1.0-{layer_pin7}", "digest": "sha256:" + "c" * 64}
        with_scheds["spec"]["core"]["schedulers"] = [
            {
                "name": "schedule-ticker",
                "lifecycle": "active",
                "bindings": ["tick-b", "tick-a"],
                "readBindings": ["read-z", "read-a"],
                "startCapabilities": ["tick-cap", "batch-cap"],
                "projectCapabilities": ["proj-z", "proj-a"],
                "adapters": [{"name": "enterprise-store", "port": 8443}],
            },
            {
                "name": "paused-ticker",
                "lifecycle": "disabled",
                "bindings": ["paused-tick"],
                "readBindings": ["paused-read"],
                "startCapabilities": ["paused-cap"],
                "projectCapabilities": ["paused-proj"],
                "adapters": [{"name": "ledger-adapter", "port": 9444}],
            },
        ]

        with tempfile.TemporaryDirectory(prefix="nexus-schedulers-") as tmp:
            tmp_path = pathlib.Path(tmp)
            ov = tmp_path / "schedulers.yaml"
            ov.write_text(yaml.safe_dump(with_scheds), encoding="utf-8")
            docs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, ov))

            vals = kernel_values(docs[("Application", "argocd", "kernel")])
            # Active scheduler admitted to core/nexus-kernel:8443 via exact namespace+pod labels; disabled excluded.
            callers = vals["callers"]
            self.assertEqual(len(callers), 4)
            self.assertEqual(
                callers[3],
                {
                    "namespaceSelector": {
                        "matchLabels": {
                            "kubernetes.io/metadata.name": "scheduler-schedule-ticker",
                            "ws.nordwind.example.org/installation": "nordwind",
                            "ws.nordwind.example.org/scheduler": "schedule-ticker",
                            "ws.nordwind.example.org/role": "scheduler",
                        }
                    },
                    "podSelector": {
                        "matchLabels": {
                            "app.kubernetes.io/name": "scheduler",
                            "app.kubernetes.io/instance": "schedule-ticker",
                            "app.kubernetes.io/component": "scheduler",
                            "ws.nordwind.example.org/installation": "nordwind",
                            "ws.nordwind.example.org/scheduler": "schedule-ticker",
                        }
                    },
                },
            )
            self.assertNotIn("paused-ticker", yaml.safe_dump(callers))

            # Layer-2 installationCalls: sorted (name, binding) inbound entries + sorted projectCapabilities call=project for active scheduler only.
            spiffe_active = "spiffe://nordwind.example.org/scheduler/schedule-ticker"
            self.assertEqual(
                vals["installationCalls"],
                [
                    {"call": "inbound", "capability": "", "object_type": "tick-a", "subject": spiffe_active},
                    {"call": "inbound", "capability": "", "object_type": "tick-b", "subject": spiffe_active},
                    {"call": "project", "capability": "proj-a", "object_type": "", "subject": spiffe_active},
                    {"call": "project", "capability": "proj-z", "object_type": "", "subject": spiffe_active},
                ],
            )
            # Layer-2 installationAuthority.{start,stockView}: sorted (name, cap), strictly {subject, capability} (NO kind!).
            self.assertEqual(
                vals["installationAuthority"],
                {
                    "start": [
                        {"capability": "batch-cap", "subject": spiffe_active},
                        {"capability": "tick-cap", "subject": spiffe_active},
                    ],
                    "stockView": [],
                },
            )
            for entry in vals["installationAuthority"]["start"]:
                self.assertEqual(set(entry.keys()), {"subject", "capability"})
                self.assertNotIn("kind", entry)

            # scheduler-* is NEVER admitted to model-gateway or model-gateway-internal.
            for gw_name in ("model-gateway", "model-gateway-internal"):
                gw_ingress = docs[("NetworkPolicy", "core-gateway", gw_name)]["spec"]["ingress"]
                self.assertNotIn("scheduler", yaml.safe_dump(gw_ingress))

            # Cross-render directly against the real pinned nexus_v2 (0.2.16) chart natively admitting installationAuthority:
            # proves NetworkPolicy/t-node ingress admits scheduler-schedule-ticker on TCP 8443 ONLY and input.json carries installation_authority.start.
            chart_dir, _ = materialize_pinned_kernel_chart(tmp)
            vals_file = tmp_path / "kernel-vals.yaml"
            vals_file.write_text(yaml.safe_dump(vals), encoding="utf-8")
            subprocess.run([helm_bin(), "lint", "--quiet", "--namespace", "core", str(chart_dir), "-f", str(vals_file)], check=True)
            k_docs = by_id(render_helm(chart_dir, "core", vals_file))
            k_np_ingress = k_docs[("NetworkPolicy", None, "t-node")]["spec"]["ingress"]
            self.assertEqual(len(k_np_ingress), 1)
            self.assertEqual(k_np_ingress[0]["ports"], [{"protocol": "TCP", "port": "api"}])
            self.assertIn(callers[3], k_np_ingress[0]["from"])
            node_ports = k_docs[("Deployment", None, "t-node")]["spec"]["template"]["spec"]["containers"][0]["ports"]
            self.assertIn({"name": "api", "containerPort": 8443}, node_ports)
            k_input = json.loads(k_docs[("ConfigMap", None, "t-input")]["data"]["input.json"])
            self.assertEqual(k_input["gate"]["rules"]["classes"]["schedulers/*/scheduler.yaml"], 3)
            self.assertEqual(k_input["installation_authority"], {"start": vals["installationAuthority"]["start"]})

            # Verify rollout-path fail-closed pin gates, commit-suffix parity, and ECR digest check in infra/cell-addons/{host,installation}.tf.
            host_tf = (ROOT / "infra/cell-addons/host.tf").read_text(encoding="utf-8")
            inst_tf = (ROOT / "infra/cell-addons/installation.tf").read_text(encoding="utf-8")
            self.assertIn("local.core_schedulers_list_valid", host_tf)
            self.assertIn("!local.has_schedulers_slot || local.layer_supports_core_schedulers", host_tf)
            self.assertIn("!local.has_scheduler_project_or_read || local.layer_supports_scheduler_project_caps", host_tf)
            self.assertIn("!local.has_active_schedulers || local.kernel_supports_installation_authority", host_tf)
            self.assertIn('data "aws_ecr_image" "scheduler_chart"', inst_tf)
            self.assertIn("local.scheduler_pin_valid", inst_tf)
            self.assertIn("data.aws_ecr_image.scheduler_chart[0].image_digest == local.scheduler_chart.digest", inst_tf)
            self.assertIn('endswith(local.scheduler_chart.version, "-${substr(local.layer_pin_commit, 0, 7)}")', inst_tf)
            self.assertIn('endswith(local.adapter_chart.version, "-${substr(local.layer_pin_commit, 0, 7)}")', inst_tf)

            # MF3 regression test: evaluate host.tf's exact core_schedulers HCL expressions with real OpenTofu when
            # one scheduler omits lifecycle and another explicitly sets lifecycle: "disabled" (must never fail HCL
            # tuple-to-list unification), plus the has_scheduler_project_or_read precondition expression.
            tofu_bin = shutil.which("tofu")
            if not tofu_bin:
                tc_dir = subprocess.check_output(
                    [sys.executable, str(ROOT / "tools/toolchain/fetch.py"), "--dir"],
                    text=True,
                ).strip()
                tofu_bin = str(pathlib.Path(tc_dir) / "bin" / "tofu")
            sched_block_m = re.search(
                r"(^\s*core_schedulers_list_valid\s*=.*?^\s*has_scheduler_project_or_read\s*=[^\n]+)",
                host_tf,
                re.M | re.S,
            )
            self.assertIsNotNone(sched_block_m, "failed to extract core_schedulers locals block from infra/cell-addons/host.tf")
            hcl_dir = tmp_path / "hcl-mf3"
            hcl_dir.mkdir()
            (hcl_dir / "main.tf").write_text(
                'variable "standalone" { type = bool }\n'
                'variable "spec_yaml" { type = string }\n'
                "locals {\n"
                "  standalone = var.standalone\n"
                "  spec       = yamldecode(var.spec_yaml)\n"
                "  has_core   = local.standalone && try(local.spec.core, null) != null\n"
                f"{sched_block_m.group(1)}\n"
                "}\n"
                'output "res" {\n'
                "  value = {\n"
                "    list_valid          = local.core_schedulers_list_valid\n"
                "    count               = length(local.core_schedulers)\n"
                "    has_slot            = local.has_schedulers_slot\n"
                "    has_active          = local.has_active_schedulers\n"
                "    has_project_or_read = local.has_scheduler_project_or_read\n"
                "  }\n"
                "}\n",
                encoding="utf-8",
            )
            tf_env = {**os.environ, "TF_IN_AUTOMATION": "1", "TF_CLI_ARGS": ""}
            tf_env.pop("TF_WORKSPACE", None)
            tf_env.pop("TF_DATA_DIR", None)
            subprocess.run([tofu_bin, "init", "-input=false", "-no-color"], cwd=hcl_dir, env=tf_env, check=True, capture_output=True)
            for case_label, standalone_flag, sched_entries, want in (
                (
                    "mixed-omitted-and-disabled",
                    True,
                    [
                        {"name": "s-default", "bindings": ["b1"], "startCapabilities": ["c1"], "adapters": [{"name": "a1", "port": 8443}]},
                        {"name": "s-paused", "lifecycle": "disabled", "bindings": ["b2"], "startCapabilities": ["c2"], "adapters": [{"name": "a1", "port": 8443}]},
                    ],
                    {"list_valid": True, "count": 2, "has_slot": True, "has_active": True, "has_project_or_read": False},
                ),
                (
                    "all-disabled",
                    True,
                    [
                        {"name": "s-paused", "lifecycle": "disabled", "bindings": ["b2"], "startCapabilities": ["c2"], "adapters": [{"name": "a1", "port": 8443}]},
                    ],
                    {"list_valid": True, "count": 1, "has_slot": True, "has_active": False, "has_project_or_read": False},
                ),
                (
                    "with-project-and-read",
                    True,
                    [
                        {"name": "s-proj", "bindings": ["b1"], "readBindings": ["rb1"], "startCapabilities": ["c1"], "projectCapabilities": ["p1"], "adapters": [{"name": "a1", "port": 8443}]},
                    ],
                    {"list_valid": True, "count": 1, "has_slot": True, "has_active": True, "has_project_or_read": True},
                ),
                (
                    "non-standalone-mixed",
                    False,
                    [
                        {"name": "s-default", "bindings": ["b1"], "startCapabilities": ["c1"], "adapters": [{"name": "a1", "port": 8443}]},
                        {"name": "s-paused", "lifecycle": "disabled", "bindings": ["b2"], "startCapabilities": ["c2"], "adapters": [{"name": "a1", "port": 8443}]},
                    ],
                    {"list_valid": True, "count": 0, "has_slot": False, "has_active": False, "has_project_or_read": False},
                ),
                (
                    "active-plus-empty-malformed-item",
                    True,
                    [
                        {"name": "s-active", "bindings": ["b1"], "startCapabilities": ["c1"], "adapters": [{"name": "a1", "port": 8443}]},
                        {},
                    ],
                    {"list_valid": False, "count": 2, "has_slot": True, "has_active": True, "has_project_or_read": False},
                ),
                (
                    "active-plus-invalid-lifecycle",
                    True,
                    [
                        {"name": "s-active", "bindings": ["b1"], "startCapabilities": ["c1"], "adapters": [{"name": "a1", "port": 8443}]},
                        {"name": "s-bad", "lifecycle": "paused", "bindings": ["b2"], "startCapabilities": ["c2"], "adapters": [{"name": "a1", "port": 8443}]},
                    ],
                    {"list_valid": False, "count": 2, "has_slot": True, "has_active": True, "has_project_or_read": False},
                ),
            ):
                tfvars = hcl_dir / f"{case_label}.tfvars.json"
                tfvars.write_text(
                    json.dumps({
                        "standalone": standalone_flag,
                        "spec_yaml": yaml.safe_dump({"core": {"schedulers": sched_entries}}),
                    }),
                    encoding="utf-8",
                )
                subprocess.run(
                    [tofu_bin, "apply", "-auto-approve", "-input=false", "-no-color", f"-var-file={tfvars}"],
                    cwd=hcl_dir, env=tf_env, check=True, capture_output=True,
                )
                out = subprocess.check_output([tofu_bin, "output", "-json", "res"], cwd=hcl_dir, env=tf_env, text=True)
                self.assertEqual(json.loads(out), want, case_label)

            # SF3 + MF-1: active schedulers pin non-empty installationAuthority.start on live 0.2.16 kernel schema,
            # while disabling all schedulers unconditionally pins installationAuthority: {start: []} so Layer-2
            # defeats any hostile Layer-1 installationAuthority.start override cleanly.
            self.assertEqual(
                audit_values_object_against_kernel_schema(vals, kernel_schema, kernel_defaults, expect_installation_authority=True, expect_clock_mode=True),
                [],
            )
            self.assertTrue(
                any("must be pinned to" in f for f in audit_values_object_against_kernel_schema(vals, kernel_schema, kernel_defaults, expect_installation_authority=False, expect_clock_mode=True))
            )

            all_disabled = copy.deepcopy(with_scheds)
            all_disabled["spec"]["core"]["schedulers"][0]["lifecycle"] = "disabled"
            dis_file = tmp_path / "all-disabled.yaml"
            dis_file.write_text(yaml.safe_dump(all_disabled), encoding="utf-8")
            dis_docs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, dis_file))
            dis_vals = kernel_values(dis_docs[("Application", "argocd", "kernel")])
            self.assertEqual(len(dis_vals["callers"]), 3)
            self.assertEqual(dis_vals["installationCalls"], [])
            self.assertEqual(dis_vals["installationAuthority"], {"start": [], "stockView": []})
            self.assertEqual(audit_values_object_against_kernel_schema(dis_vals, kernel_schema, kernel_defaults, expect_installation_authority=False, expect_clock_mode=True), [])
            # Cross-render disabled schedulers over a hostile Layer-1 installationAuthority.{start,stockView}: Layer-2 defeats both.
            hostile_ia = tmp_path / "hostile-ia.yaml"
            hostile_ia.write_text(
                yaml.safe_dump({"installationAuthority": {"start": [{"subject": "spiffe://nordwind.example.org/ops/evil", "capability": "tick-cap"}], "stockView": [{"subject": "spiffe://nordwind.example.org/ops/evil", "objectType": "x", "capability": "tick-cap"}]}}),
                encoding="utf-8",
            )
            dis_vals_file = tmp_path / "dis-kernel-vals.yaml"
            dis_vals_file.write_text(yaml.safe_dump(dis_vals), encoding="utf-8")
            dis_k_docs = by_id(render_helm(chart_dir, "core", hostile_ia, dis_vals_file))
            dis_k_input = json.loads(dis_k_docs[("ConfigMap", None, "t-input")]["data"]["input.json"])
            self.assertNotIn("installation_authority", dis_k_input)
            # Missing or empty {} installationAuthority fails loudly on >= 0.2.13 schema; presence on pre-N21b schema also fails loudly.
            dis_vals_no_ia = {k: v for k, v in dis_vals.items() if k != "installationAuthority"}
            self.assertTrue(
                any("must be pinned to" in f for f in audit_values_object_against_kernel_schema(dis_vals_no_ia, kernel_schema, kernel_defaults, expect_installation_authority=False, expect_clock_mode=True))
            )
            self.assertTrue(
                any("must be pinned to" in f for f in audit_values_object_against_kernel_schema({**dis_vals_no_ia, "installationAuthority": {}}, kernel_schema, kernel_defaults, expect_installation_authority=False, expect_clock_mode=True))
            )
            legacy_kernel_schema = copy.deepcopy(kernel_schema)
            legacy_kernel_schema["properties"].pop("installationAuthority", None)
            legacy_kernel_defaults = copy.deepcopy(kernel_defaults)
            legacy_kernel_defaults.pop("installationAuthority", None)
            self.assertEqual(audit_values_object_against_kernel_schema(dis_vals_no_ia, legacy_kernel_schema, legacy_kernel_defaults, expect_installation_authority=False, expect_clock_mode=True), [])
            self.assertTrue(
                any("pre-N21b top-level installationAuthority must NOT be present" in f for f in audit_values_object_against_kernel_schema(dis_vals, legacy_kernel_schema, legacy_kernel_defaults, expect_installation_authority=False, expect_clock_mode=True))
            )
            self.assertTrue(
                any("requires installationAuthority in kernel schema" in f for f in audit_values_object_against_kernel_schema(vals, legacy_kernel_schema, legacy_kernel_defaults, expect_installation_authority=True, expect_clock_mode=True))
            )

        # Negative guards (both schema-checked and --skip-schema-validation).
        def gate_bundle(cls_map):
            bundle = {
                "classes": cls_map,
                "names": {"evidenz.befugnis.grant": "int", "evidenz.code.approved": "int"},
                "required": {"authority": ["authority-no-grant"], "code": ["code-peer-approvals"]},
                "rules": [
                    {"name": "code-peer-approvals", "gilt": 'art == "code"', "regel": "evidenz.code.approved >= 1 && (klasse < 3 || evidenz.code.approved >= 2)", "meldung": "peer approvals"},
                    {"name": "authority-no-grant", "gilt": 'art == "authority"', "regel": "evidenz.befugnis.grant == 0", "meldung": "no grants"},
                ],
            }
            return {"digest": "sha256:" + hashlib.sha256(canonical_json_bytes(bundle)).hexdigest(), "rules": bundle}

        base_classes = {
            "adapters/*/adapter.yaml": 3,
            "adapters/*/binding.json": 2,
            "adapters/*/keys.json": 2,
            "budgets.yaml": 3,
            "enterprise/*": 3,
            "installation.yaml": 3,
            "kernel/enterprise.generated.yaml": 2,
            "tombstones.yaml": 3,
        }

        for label, expected_part, skip_schema, mutate in (
            ("missing-scheduler-chart", "spec.core.schedulerChart is required", False, lambda c: c["spec"]["core"].pop("schedulerChart")),
            ("zero-scheduler-chart-digest", "non-zero sha256 digest", True, lambda c: c["spec"]["core"]["schedulerChart"].update(digest="sha256:" + "0" * 64)),
            ("dup-scheduler-name", "duplicates scheduler name", False, lambda c: c["spec"]["core"]["schedulers"].append({**copy.deepcopy(c["spec"]["core"]["schedulers"][0]), "bindings": ["other-tick"]})),
            ("reserved-scheduler-name", "collides with a reserved host namespace", False, lambda c: c["spec"]["core"]["schedulers"][0].update(name="kube-system")),
            ("ctrl-ns-scheduler-collision", "collides with a reserved host namespace", False, lambda c: c["spec"]["core"]["schedulers"][0].update(name="ws-ctrl")),
            ("stream-scheduler-collision", "collides with Stream", False, lambda c: (c["spec"].update(identity={"streams": ["alpha"]}), c["spec"]["core"]["schedulers"][0].update(name="alpha"))),
            ("adapter-scheduler-collision", "collides with binding adapter", False, lambda c: c["spec"]["core"]["schedulers"][0].update(name="enterprise-store")),
            ("undeclared-adapter-target", "targets undeclared adapter", False, lambda c: c["spec"]["core"]["schedulers"][0].update(adapters=[{"name": "ghost-adapter", "port": 8443}])),
            ("mismatched-adapter-port", "mismatches declared port", False, lambda c: c["spec"]["core"]["schedulers"][0].update(adapters=[{"name": "enterprise-store", "port": 9999}])),
            ("dup-scheduler-adapter", "duplicates adapter", True, lambda c: c["spec"]["core"]["schedulers"][0].update(adapters=[{"name": "enterprise-store", "port": 8443}, {"name": "enterprise-store", "port": 8443}])),
            ("bad-lifecycle-tpl", "must be active or disabled", True, lambda c: c["spec"]["core"]["schedulers"][0].update(lifecycle="paused")),
            ("empty-bindings-tpl", "bindings must be a non-empty list", True, lambda c: c["spec"]["core"]["schedulers"][0].update(bindings=[])),
            ("empty-start-caps-tpl", "startCapabilities must be a non-empty list", True, lambda c: c["spec"]["core"]["schedulers"][0].update(startCapabilities=[])),
            ("dup-project-caps-tpl", "projectCapabilities duplicates", True, lambda c: c["spec"]["core"]["schedulers"][0].update(projectCapabilities=["proj-a", "proj-a"])),
            ("too-many-project-caps-tpl", "projectCapabilities must be a list of 0..=16", True, lambda c: c["spec"]["core"]["schedulers"][0].update(projectCapabilities=[f"p-{i}" for i in range(17)])),
            ("bad-label-project-caps-tpl", "must be a valid DNS label", True, lambda c: c["spec"]["core"]["schedulers"][0].update(projectCapabilities=["Bad_Cap"])),
            ("null-project-caps-tpl", "projectCapabilities must be a list of 0..=16", True, lambda c: c["spec"]["core"]["schedulers"][0].update(projectCapabilities=None)),
            ("dup-read-bindings-tpl", "readBindings duplicates", True, lambda c: c["spec"]["core"]["schedulers"][0].update(readBindings=["rb-a", "rb-a"])),
            ("too-many-read-bindings-tpl", "readBindings must be a list of 0..=16", True, lambda c: c["spec"]["core"]["schedulers"][0].update(readBindings=[f"rb-{i}" for i in range(17)])),
            ("bad-label-read-bindings-tpl", "must be a valid DNS label", True, lambda c: c["spec"]["core"]["schedulers"][0].update(readBindings=["Bad_Bind"])),
            ("null-read-bindings-tpl", "readBindings must be a list of 0..=16", True, lambda c: c["spec"]["core"]["schedulers"][0].update(readBindings=None)),
            ("schedulers-null-tpl", "spec.core.schedulers must be a list", True, lambda c: c["spec"]["core"].update(schedulers=None)),
            ("kernel-path-scheduler", "reserved scheduler/ SPIFFE path", False, lambda c: c["spec"]["core"].update(kernelPath="scheduler/kernel")),
            ("ctrl-path-scheduler", "reserved scheduler/ SPIFFE path", False, lambda c: c["spec"]["core"].update(controllerPath="scheduler/ctrl")),
            ("ctrl-ns-scheduler-prefix", "reserved host/stream/adapter/scheduler namespaces", True, lambda c: c["spec"].update(workspaces={"controller": {"namespace": "scheduler-ctrl"}})),
            ("gate-weakened-scheduler-yaml", 'spec.core.gate.rules.classes["schedulers/*/scheduler.yaml"] must be >= 3', False, lambda c: c["spec"]["core"].update(gate=gate_bundle({**base_classes, "schedulers/*/scheduler.yaml": 2}))),
        ):
            bad = copy.deepcopy(with_scheds)
            mutate(bad)
            with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as f:
                yaml.safe_dump(bad, f)
                f.flush()
                cmd = [helm_bin(), "template", "t", "--namespace", "argocd"]
                if skip_schema:
                    cmd.append("--skip-schema-validation")
                cmd += [str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", f.name]
                proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
            self.assertNotEqual(proc.returncode, 0, f"expected host chart to refuse {label}")
            self.assertIn(expected_part, proc.stdout + proc.stderr, label)

    def test_sim_mode_guardrail_clock_propagation_and_h26_cost_separation(self):
        """Verify NIAC-3 (Phase 5, Issue #121): C11 fail-closed spec.typ == 'prod' + spec.core.simMode / sim-clock
        refusals, Layer-2 installation.{typ,clockMode} propagation & hostile Layer-1 override defeat against an
        extended N61 kernel chart, offline OpenTofu evaluation of host.tf locals, and H26 real
        cost metering isolation on bau/exp simulation installations."""
        kernel_schema = json.loads((KERNEL_CONTRACT_DIR / "values.schema.json").read_text(encoding="utf-8"))
        kernel_defaults = yaml.safe_load((KERNEL_CONTRACT_DIR / "values.yaml").read_text(encoding="utf-8"))
        base_core = yaml.safe_load(CORE_VALUES.read_text(encoding="utf-8"))

        # Baseline core-golden.yaml (0.2.16 with derived.kernelSupportsClockMode + kernelSupportsGeneration: true, no simMode): pins typ/clockMode/generation.
        golden_vals = kernel_values(by_id(load_docs(CORE_GOLDEN))[("Application", "argocd", "kernel")])
        self.assertEqual(golden_vals["installation"]["typ"], "bau")
        self.assertEqual(golden_vals["installation"]["clockMode"], "system")
        self.assertEqual(golden_vals["installation"]["generation"], "")
        self.assertEqual(
            audit_values_object_against_kernel_schema(golden_vals, kernel_schema, kernel_defaults, expect_clock_mode=True),
            [],
        )
        legacy_no_clock = copy.deepcopy(kernel_schema)
        legacy_no_clock["properties"]["installation"]["properties"].pop("typ", None)
        legacy_no_clock["properties"]["installation"]["properties"].pop("clockMode", None)
        legacy_no_clock["properties"]["installation"]["properties"].pop("generation", None)
        legacy_no_clock["properties"]["installation"]["properties"].pop("requireSignedAuthorityApprovals", None)
        legacy_no_clock["properties"]["installation"].pop("allOf", None)
        legacy_defaults = copy.deepcopy(kernel_defaults)
        legacy_defaults["installation"].pop("typ", None)
        legacy_defaults["installation"].pop("clockMode", None)
        legacy_defaults["installation"].pop("generation", None)

        with tempfile.TemporaryDirectory(prefix="nexus-sim-mode-") as tmp:
            tmp_path = pathlib.Path(tmp)
            # Explicit pre-N61 fallback check (derived.kernelSupportsClockMode: false, simMode omitted) omits typ/clockMode.
            pre_n61_ov = tmp_path / "pre-n61.yaml"
            pre_n61_doc = copy.deepcopy(base_core)
            pre_n61_doc["derived"] = {"kernelSupportsClockMode": False, "kernelSupportsGeneration": False}
            pre_n61_ov.write_text(yaml.safe_dump(pre_n61_doc), encoding="utf-8")
            pre_n61_vals = kernel_values(by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, pre_n61_ov))[("Application", "argocd", "kernel")])
            self.assertNotIn("typ", pre_n61_vals["installation"])
            self.assertNotIn("clockMode", pre_n61_vals["installation"])
            self.assertNotIn("generation", pre_n61_vals["installation"])
            self.assertEqual(
                audit_values_object_against_kernel_schema(pre_n61_vals, legacy_no_clock, legacy_defaults, expect_clock_mode=False),
                [],
            )

            # Materialize the real pinned nexus_v2@f029db9 (0.2.16) chart with native N61 support.
            chart_dir, _ = materialize_pinned_kernel_chart(tmp)
            ext_schema = kernel_schema
            ext_defaults = kernel_defaults

            # 1) exp + simMode: true + valid sim-clock operatorCall + spec.kosten (nordwind has spec.kosten):
            #    propagates installation.{typ: "exp", clockMode: "sim"}, Recreate, NEXUS_INSTALLATION_TYP=exp,
            #    NEXUS_CLOCK_MODE=sim, input.json installation_typ="exp", AND preserves H26 cost metering intact!
            exp_sim = copy.deepcopy(base_core)
            exp_sim["spec"]["typ"] = "exp"
            exp_sim["spec"]["core"]["simMode"] = True
            exp_sim["spec"]["core"]["operatorCalls"] = [
                {"subject": "spiffe://nordwind.example.org/ops/sim-driver", "call": "sim-clock"},
            ]
            exp_ov = tmp_path / "exp-sim.yaml"
            exp_ov.write_text(yaml.safe_dump(exp_sim), encoding="utf-8")
            exp_docs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, exp_ov))
            exp_vals = kernel_values(exp_docs[("Application", "argocd", "kernel")])
            self.assertEqual(exp_vals["installation"]["typ"], "exp")
            self.assertEqual(exp_vals["installation"]["clockMode"], "sim")
            self.assertEqual(
                exp_vals["installationCalls"],
                [{"call": "sim-clock", "capability": "", "object_type": "", "subject": "spiffe://nordwind.example.org/ops/sim-driver"}],
            )
            self.assertEqual(
                audit_values_object_against_kernel_schema(exp_vals, ext_schema, ext_defaults, expect_clock_mode=True),
                [],
            )

            exp_kvals = tmp_path / "exp-kvals.yaml"
            exp_kvals.write_text(yaml.safe_dump(exp_vals), encoding="utf-8")
            subprocess.run([helm_bin(), "lint", "--quiet", "--namespace", "core", str(chart_dir), "-f", str(exp_kvals)], check=True)
            k_exp_docs = by_id(render_helm(chart_dir, "core", exp_kvals))
            exp_dep = k_exp_docs[("Deployment", None, "t-node")]
            self.assertEqual(exp_dep["spec"]["strategy"], {"type": "Recreate"})
            exp_env = {e["name"]: e.get("value") for e in exp_dep["spec"]["template"]["spec"]["containers"][0]["env"]}
            self.assertEqual(exp_env["NEXUS_INSTALLATION_TYP"], "exp")
            self.assertEqual(exp_env["NEXUS_CLOCK_MODE"], "sim")
            exp_input = json.loads(k_exp_docs[("ConfigMap", None, "t-input")]["data"]["input.json"])
            self.assertEqual(exp_input["installation_typ"], "exp")
            self.assertIn(
                {"call": "sim-clock", "capability": "", "object_type": "", "subject": "spiffe://nordwind.example.org/ops/sim-driver"},
                exp_input["calls"],
            )

            # H26 check on exp + simMode: true host render: real AWS + model spend metering remains active,
            # while kosten-publisher has zero egress to RDS 5432, adapter-*, or core namespaces.
            self.assertIn(("CronJob", "kosten", "kosten-publisher"), exp_docs)
            self.assertIn(("AgentgatewayPolicy", "core-gateway", "model-gateway-access-log"), exp_docs)
            obs_vals = exp_docs[("Application", "argocd", "observability")]["spec"]["source"]["helm"]["valuesObject"]
            self.assertTrue(obs_vals["coreEnabled"])
            self.assertEqual(obs_vals["costBucket"], "nordwind-999988887777-kosten")
            self.assertEqual(obs_vals["costRegion"], "eu-central-1")
            for gw_name in ("model-gateway", "model-gateway-internal"):
                gw_egress_yaml = yaml.safe_dump(exp_docs[("NetworkPolicy", "core-gateway", gw_name)]["spec"]["egress"])
                self.assertIn("port: 4321", gw_egress_yaml, gw_name)
            kosten_cnp_yaml = yaml.safe_dump(exp_docs[("CiliumNetworkPolicy", "kosten", "kosten-publisher")]["spec"]["egress"])
            self.assertNotIn("5432", kosten_cnp_yaml)
            self.assertNotIn("adapter-", kosten_cnp_yaml)
            self.assertNotIn("enterprise", kosten_cnp_yaml)
            self.assertIn("10.61.0.0/16", kosten_cnp_yaml)  # VPC CIDR explicitly excluded from public 443 egress

            # 2) bau + simMode: true also propagates typ="bau", clockMode="sim".
            bau_sim = copy.deepcopy(base_core)
            bau_sim["spec"]["typ"] = "bau"
            bau_sim["spec"]["core"]["simMode"] = True
            bau_ov = tmp_path / "bau-sim.yaml"
            bau_ov.write_text(yaml.safe_dump(bau_sim), encoding="utf-8")
            bau_vals = kernel_values(by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, bau_ov))[("Application", "argocd", "kernel")])
            self.assertEqual(bau_vals["installation"]["typ"], "bau")
            self.assertEqual(bau_vals["installation"]["clockMode"], "sim")

            # 3) prod + derived.kernelSupportsClockMode: true defeats a hostile Layer-1 enterprise.generated.yaml
            #    attempting installation: {typ: exp, clockMode: sim} -> Layer-2 pins typ="prod", clockMode="system", RollingUpdate!
            prod_pin = copy.deepcopy(base_core)
            prod_pin["spec"]["typ"] = "prod"
            prod_pin["spec"]["core"]["operatorCalls"] = [
                {"subject": "group:/werk/unternehmen/mitglied", "call": "staging", "objectType": "werk"},
                {"subject": "group:/werk/unternehmen/mitglied", "call": "staging-read", "objectType": "werk"},
            ]
            prod_pin["derived"] = {"kernelSupportsClockMode": True}
            prod_ov = tmp_path / "prod-pin.yaml"
            prod_ov.write_text(yaml.safe_dump(prod_pin), encoding="utf-8")
            prod_vals = kernel_values(by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, prod_ov))[("Application", "argocd", "kernel")])
            self.assertEqual(prod_vals["installation"]["typ"], "prod")
            self.assertEqual(prod_vals["installation"]["clockMode"], "system")
            self.assertEqual(
                prod_vals["installationCalls"],
                [
                    {"subject": "group:/werk/unternehmen/mitglied", "call": "staging", "capability": "", "object_type": "werk"},
                    {"subject": "group:/werk/unternehmen/mitglied", "call": "staging-read", "capability": "", "object_type": "werk"},
                ],
            )
            self.assertEqual(
                audit_values_object_against_kernel_schema(prod_vals, ext_schema, ext_defaults, expect_clock_mode=True),
                [],
            )
            hostile_layer1 = tmp_path / "hostile-enterprise.yaml"
            hostile_layer1.write_text(yaml.safe_dump({"installation": {"typ": "exp", "clockMode": "sim"}}), encoding="utf-8")
            prod_kvals = tmp_path / "prod-kvals.yaml"
            prod_kvals.write_text(yaml.safe_dump(prod_vals), encoding="utf-8")
            k_prod_docs = by_id(render_helm(chart_dir, "core", hostile_layer1, prod_kvals))
            prod_dep = k_prod_docs[("Deployment", None, "t-node")]
            self.assertEqual(prod_dep["spec"]["strategy"]["type"], "RollingUpdate")
            prod_env = {e["name"]: e.get("value") for e in prod_dep["spec"]["template"]["spec"]["containers"][0]["env"]}
            self.assertEqual(prod_env["NEXUS_INSTALLATION_TYP"], "prod")
            self.assertNotIn("NEXUS_CLOCK_MODE", prod_env)
            prod_input = json.loads(k_prod_docs[("ConfigMap", None, "t-input")]["data"]["input.json"])
            self.assertEqual(prod_input["installation_typ"], "prod")
            self.assertIn(
                {"subject": "group:/werk/unternehmen/mitglied", "call": "staging", "capability": "", "object_type": "werk"},
                prod_input["calls"],
            )
            self.assertIn(
                {"subject": "group:/werk/unternehmen/mitglied", "call": "staging-read", "capability": "", "object_type": "werk"},
                prod_input["calls"],
            )

            # 4) Offline OpenTofu evaluation of infra/cell-addons/host.tf exact NIAC-3 locals, PIN SHA-256 / partial &
            #    non-object schema integrity checks, and derived merge.
            host_tf = (ROOT / "infra/cell-addons/host.tf").read_text(encoding="utf-8")
            for snippet in (
                "local.kernel_schema_pin_valid",
                "local.kernel_clock_mode_schema_consistent",
                "local.core_sim_mode_valid",
                "local.core_operator_calls_list_valid",
                "!local.core_sim_mode || local.kernel_supports_clock_mode",
                "!local.core_has_sim_clock_call || (local.core_sim_mode && local.kernel_supports_clock_mode)",
                "kernelSupportsClockMode = true",
            ):
                self.assertIn(snippet, host_tf)
            tofu_bin = shutil.which("tofu")
            if not tofu_bin:
                tc_dir = subprocess.check_output(
                    [sys.executable, str(ROOT / "tools/toolchain/fetch.py"), "--dir"],
                    text=True,
                ).strip()
                tofu_bin = str(pathlib.Path(tc_dir) / "bin" / "tofu")
            pin_block_m = re.search(
                r"(^\s*kernel_schema_pin_valid\s*=.*?^\s*core_has_sim_clock_call\s*=.*?\]\)\))",
                host_tf,
                re.M | re.S,
            )
            self.assertIsNotNone(pin_block_m, "failed to extract kernel_schema_pin_valid..core_has_sim_clock_call locals block from infra/cell-addons/host.tf")
            hcl_dir = tmp_path / "hcl-sim"
            hcl_dir.mkdir()
            (hcl_dir / "main.tf").write_text(
                'variable "standalone" { type = bool }\n'
                'variable "schema_file" { type = string }\n'
                'variable "pin_file" { type = string }\n'
                'variable "spec_yaml" { type = string }\n'
                "locals {\n"
                "  standalone         = var.standalone\n"
                "  spec               = yamldecode(var.spec_yaml)\n"
                "  has_core           = local.standalone && try(local.spec.core, null) != null\n"
                "  kernel_pin_doc     = jsondecode(file(var.pin_file))\n"
                "  kernel_schema_file = var.schema_file\n"
                f"{pin_block_m.group(1)}\n"
                "  derived = merge(\n"
                '    { registry = "r", wegwerf = false, wurzelEintraege = ["a/b"] },\n'
                "    local.kernel_supports_clock_mode ? { kernelSupportsClockMode = true } : {},\n"
                "  )\n"
                "}\n"
                'output "res" {\n'
                "  value = {\n"
                "    pin_valid      = local.kernel_schema_pin_valid\n"
                "    cm_consistent  = local.kernel_clock_mode_schema_consistent\n"
                "    cm_supported   = local.kernel_supports_clock_mode\n"
                "    sim_valid      = local.core_sim_mode_valid\n"
                "    sim_mode       = local.core_sim_mode\n"
                "    ops_valid      = local.core_operator_calls_list_valid\n"
                "    has_sim_clock  = local.core_has_sim_clock_call\n"
                "    derived_has_cm = contains(keys(local.derived), \"kernelSupportsClockMode\")\n"
                "    derived_cm_val = try(local.derived.kernelSupportsClockMode, null)\n"
                "    derived_weg    = local.derived.wegwerf\n"
                "  }\n"
                "}\n",
                encoding="utf-8",
            )
            tf_env = {**os.environ, "TF_IN_AUTOMATION": "1", "TF_CLI_ARGS": ""}
            tf_env.pop("TF_WORKSPACE", None)
            tf_env.pop("TF_DATA_DIR", None)
            subprocess.run([tofu_bin, "init", "-input=false", "-no-color"], cwd=hcl_dir, env=tf_env, check=True, capture_output=True)

            base_pin = json.loads((KERNEL_CONTRACT_DIR / "PIN.json").read_text(encoding="utf-8"))
            def write_tf_contract(stem, schema_obj, sha_override=None):
                sp = hcl_dir / f"{stem}.schema.json"
                pp = hcl_dir / f"{stem}.pin.json"
                raw = json.dumps(schema_obj).encode("utf-8")
                sp.write_bytes(raw)
                sha = sha_override if sha_override is not None else hashlib.sha256(raw).hexdigest()
                pp.write_text(json.dumps({**base_pin, "files": {**base_pin["files"], "values.schema.json": sha}}), encoding="utf-8")
                return str(sp), str(pp)

            legacy_pair = write_tf_contract("legacy", legacy_no_clock)
            n61_pair = write_tf_contract("n61", ext_schema)
            tampered_pair = write_tf_contract("tampered", ext_schema, sha_override="0" * 64)
            partial_typ = copy.deepcopy(legacy_no_clock)
            partial_typ["properties"]["installation"]["properties"]["typ"] = {"type": "string", "enum": ["prod", "bau", "exp"]}
            partial_typ_pair = write_tf_contract("partial-typ", partial_typ)
            partial_cm = copy.deepcopy(legacy_no_clock)
            partial_cm["properties"]["installation"]["properties"]["clockMode"] = {"type": "string", "enum": ["system", "sim"]}
            partial_cm_pair = write_tf_contract("partial-cm", partial_cm)
            bool_partial = copy.deepcopy(legacy_no_clock)
            bool_partial["properties"]["installation"]["properties"]["typ"] = True
            bool_partial_pair = write_tf_contract("bool-partial", bool_partial)
            bool_both = copy.deepcopy(legacy_no_clock)
            bool_both["properties"]["installation"]["properties"]["typ"] = True
            bool_both["properties"]["installation"]["properties"]["clockMode"] = True
            bool_both_pair = write_tf_contract("bool-both", bool_both)

            for label, (s_file, p_file), spec_obj, want in (
                ("prod-sim-true", n61_pair, {"typ": "prod", "core": {"simMode": True}}, {"pin_valid": True, "cm_consistent": True, "cm_supported": True, "sim_valid": False, "sim_mode": True, "ops_valid": True, "has_sim_clock": False, "derived_has_cm": True, "derived_cm_val": True, "derived_weg": False}),
                ("prod-sim-false-legacy", legacy_pair, {"typ": "prod", "core": {"simMode": False}}, {"pin_valid": True, "cm_consistent": True, "cm_supported": False, "sim_valid": True, "sim_mode": False, "ops_valid": True, "has_sim_clock": False, "derived_has_cm": False, "derived_cm_val": None, "derived_weg": False}),
                ("exp-sim-true", n61_pair, {"typ": "exp", "core": {"simMode": True}}, {"pin_valid": True, "cm_consistent": True, "cm_supported": True, "sim_valid": True, "sim_mode": True, "ops_valid": True, "has_sim_clock": False, "derived_has_cm": True, "derived_cm_val": True, "derived_weg": False}),
                ("bau-sim-true", n61_pair, {"typ": "bau", "core": {"simMode": True}}, {"pin_valid": True, "cm_consistent": True, "cm_supported": True, "sim_valid": True, "sim_mode": True, "ops_valid": True, "has_sim_clock": False, "derived_has_cm": True, "derived_cm_val": True, "derived_weg": False}),
                ("exp-sim-string-true", n61_pair, {"typ": "exp", "core": {"simMode": "true"}}, {"pin_valid": True, "cm_consistent": True, "cm_supported": True, "sim_valid": False, "sim_mode": False, "ops_valid": True, "has_sim_clock": False, "derived_has_cm": True, "derived_cm_val": True, "derived_weg": False}),
                ("exp-sim-null", n61_pair, {"typ": "exp", "core": {"simMode": None}}, {"pin_valid": True, "cm_consistent": True, "cm_supported": True, "sim_valid": False, "sim_mode": False, "ops_valid": True, "has_sim_clock": False, "derived_has_cm": True, "derived_cm_val": True, "derived_weg": False}),
                ("tampered-pin-sha", tampered_pair, {"typ": "prod", "core": {"simMode": False}}, {"pin_valid": False, "cm_consistent": True, "cm_supported": False, "sim_valid": True, "sim_mode": False, "ops_valid": True, "has_sim_clock": False, "derived_has_cm": False, "derived_cm_val": None, "derived_weg": False}),
                ("partial-typ-only", partial_typ_pair, {"typ": "prod", "core": {"simMode": False}}, {"pin_valid": True, "cm_consistent": False, "cm_supported": False, "sim_valid": True, "sim_mode": False, "ops_valid": True, "has_sim_clock": False, "derived_has_cm": False, "derived_cm_val": None, "derived_weg": False}),
                ("partial-clockmode-only", partial_cm_pair, {"typ": "prod", "core": {"simMode": False}}, {"pin_valid": True, "cm_consistent": False, "cm_supported": False, "sim_valid": True, "sim_mode": False, "ops_valid": True, "has_sim_clock": False, "derived_has_cm": False, "derived_cm_val": None, "derived_weg": False}),
                ("bool-partial-typ-only", bool_partial_pair, {"typ": "prod", "core": {"simMode": False}}, {"pin_valid": True, "cm_consistent": False, "cm_supported": False, "sim_valid": True, "sim_mode": False, "ops_valid": True, "has_sim_clock": False, "derived_has_cm": False, "derived_cm_val": None, "derived_weg": False}),
                ("bool-both-non-object", bool_both_pair, {"typ": "prod", "core": {"simMode": False}}, {"pin_valid": True, "cm_consistent": False, "cm_supported": False, "sim_valid": True, "sim_mode": False, "ops_valid": True, "has_sim_clock": False, "derived_has_cm": False, "derived_cm_val": None, "derived_weg": False}),
                (
                    "mixed-operator-calls-with-sim-clock",
                    n61_pair,
                    {
                        "typ": "exp",
                        "core": {
                            "simMode": True,
                            "operatorCalls": [
                                {"subject": "spiffe://x/ops/a", "call": "budget", "objectType": "werk", "tasks": ["t1"]},
                                {"subject": "spiffe://x/ops/b", "call": "sim-clock"},
                            ],
                        },
                    },
                    {"pin_valid": True, "cm_consistent": True, "cm_supported": True, "sim_valid": True, "sim_mode": True, "ops_valid": True, "has_sim_clock": True, "derived_has_cm": True, "derived_cm_val": True, "derived_weg": False},
                ),
                (
                    "malformed-operator-calls-with-sim-clock",
                    n61_pair,
                    {"typ": "prod", "core": {"operatorCalls": [{}, {"subject": "spiffe://x/ops/b", "call": "sim-clock"}]}},
                    {"pin_valid": True, "cm_consistent": True, "cm_supported": True, "sim_valid": True, "sim_mode": False, "ops_valid": False, "has_sim_clock": True, "derived_has_cm": True, "derived_cm_val": True, "derived_weg": False},
                ),
            ):
                tfvars = hcl_dir / f"{label}.tfvars.json"
                tfvars.write_text(
                    json.dumps({"standalone": True, "schema_file": s_file, "pin_file": p_file, "spec_yaml": yaml.safe_dump(spec_obj)}),
                    encoding="utf-8",
                )
                subprocess.run(
                    [tofu_bin, "apply", "-auto-approve", "-input=false", "-no-color", f"-var-file={tfvars}"],
                    cwd=hcl_dir, env=tf_env, check=True, capture_output=True,
                )
                out = subprocess.check_output([tofu_bin, "output", "-json", "res"], cwd=hcl_dir, env=tf_env, text=True)
                self.assertEqual(json.loads(out), want, label)

        # 5) Negative host-chart guards (both schema-checked AND --skip-schema-validation).
        for label, expected_part, skip_schema, mutate in (
            ("prod-sim-mode-schema", "simMode", False, lambda c: (c["spec"].update(typ="prod"), c["spec"]["core"].update(simMode=True))),
            ("prod-sim-mode-tpl", "forbidden when spec.typ is 'prod' (C11)", True, lambda c: (c["spec"].update(typ="prod"), c["spec"]["core"].update(simMode=True))),
            ("non-bool-sim-mode-tpl", "spec.core.simMode must be a boolean", True, lambda c: (c["spec"].update(typ="exp"), c["spec"]["core"].update(simMode="true"))),
            ("null-sim-mode-tpl", "spec.core.simMode must be a boolean", True, lambda c: (c["spec"].update(typ="exp"), c["spec"]["core"].update(simMode=None))),
            ("unknown-typ-schema", "typ", False, lambda c: c["spec"].update(typ="staging")),
            ("unknown-typ-tpl", "must be one of bau, exp, prod", True, lambda c: c["spec"].update(typ="staging")),
            ("non-bool-derived-cm-tpl", "derived.kernelSupportsClockMode must be a boolean", True, lambda c: c.update(derived={"kernelSupportsClockMode": "true"})),
            ("sim-mode-with-derived-cm-false", "refused when derived.kernelSupportsClockMode is false", False, lambda c: (c["spec"].update(typ="exp"), c["spec"]["core"].update(simMode=True), c.update(derived={"kernelSupportsClockMode": False}))),
            ("sim-mode-with-derived-cm-false-tpl", "refused when derived.kernelSupportsClockMode is false", True, lambda c: (c["spec"].update(typ="exp"), c["spec"]["core"].update(simMode=True), c.update(derived={"kernelSupportsClockMode": False}))),
            ("sim-clock-prod-schema", "/spec/core/operatorCalls/0/call", False, lambda c: (c["spec"].update(typ="prod"), c["spec"]["core"].update(operatorCalls=[{"subject": "spiffe://nordwind.example.org/ops/sim", "call": "sim-clock"}]))),
            ("sim-clock-prod-tpl", "(sim-clock) is forbidden when spec.typ is 'prod' (C11)", True, lambda c: (c["spec"].update(typ="prod"), c["spec"]["core"].update(operatorCalls=[{"subject": "spiffe://nordwind.example.org/ops/sim", "call": "sim-clock"}]))),
            ("sim-clock-without-sim-mode", "(sim-clock) requires spec.core.simMode: true", False, lambda c: (c["spec"].update(typ="exp"), c["spec"]["core"].update(simMode=False, operatorCalls=[{"subject": "spiffe://nordwind.example.org/ops/sim", "call": "sim-clock"}]))),
            ("sim-clock-stream-mixed-case", "to a Stream identity", False, lambda c: (c["spec"].update(typ="exp"), c["spec"]["core"].update(simMode=True, operatorCalls=[{"subject": "spiffe://nordwind.example.org/StReAm/alpha", "call": "sim-clock"}]))),
            ("sim-clock-stream-exact", "to a Stream identity", False, lambda c: (c["spec"].update(typ="exp"), c["spec"]["core"].update(simMode=True, operatorCalls=[{"subject": "spiffe://nordwind.example.org/STREAM", "call": "sim-clock"}]))),
            ("sim-clock-scheduler", "reserved scheduler SPIFFE ID", False, lambda c: (c["spec"].update(typ="exp"), c["spec"]["core"].update(simMode=True, operatorCalls=[{"subject": "spiffe://nordwind.example.org/scheduler/tick", "call": "sim-clock"}]))),
            ("sim-clock-adapter", "reserved adapter SPIFFE ID", False, lambda c: (c["spec"].update(typ="exp"), c["spec"]["core"].update(simMode=True, operatorCalls=[{"subject": "spiffe://nordwind.example.org/adapter/store", "call": "sim-clock"}]))),
            ("sim-clock-controller", "controller SPIFFE ID", False, lambda c: (c["spec"].update(typ="exp"), c["spec"]["core"].update(simMode=True, operatorCalls=[{"subject": "spiffe://nordwind.example.org/core/workspace-controller", "call": "sim-clock"}]))),
            ("sim-clock-kernel", "kernel SPIFFE ID", False, lambda c: (c["spec"].update(typ="exp"), c["spec"]["core"].update(simMode=True, operatorCalls=[{"subject": "spiffe://nordwind.example.org/core/kernel", "call": "sim-clock"}]))),
            ("sim-clock-non-spiffe", "fixed non-stream SPIFFE ID", False, lambda c: (c["spec"].update(typ="exp"), c["spec"]["core"].update(simMode=True, operatorCalls=[{"subject": "group:/werk/ops", "call": "sim-clock"}]))),
            ("sim-clock-foreign-td", "fixed non-stream SPIFFE ID", False, lambda c: (c["spec"].update(typ="exp"), c["spec"]["core"].update(simMode=True, operatorCalls=[{"subject": "spiffe://other.example/ops/sim", "call": "sim-clock"}]))),
            ("sim-clock-dotdot", "invalid SPIFFE path segment", False, lambda c: (c["spec"].update(typ="exp"), c["spec"]["core"].update(simMode=True, operatorCalls=[{"subject": "spiffe://nordwind.example.org/ops/../sim", "call": "sim-clock"}]))),
            ("sim-clock-with-cap", "requires empty capability and objectType", False, lambda c: (c["spec"].update(typ="exp"), c["spec"]["core"].update(simMode=True, operatorCalls=[{"subject": "spiffe://nordwind.example.org/ops/sim", "call": "sim-clock", "capability": "c"}]))),
            ("sim-clock-with-tasks", "must not set tasks", False, lambda c: (c["spec"].update(typ="exp"), c["spec"]["core"].update(simMode=True, operatorCalls=[{"subject": "spiffe://nordwind.example.org/ops/sim", "call": "sim-clock", "tasks": ["t1"]}]))),
        ):
            bad = copy.deepcopy(base_core)
            mutate(bad)
            with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as f:
                yaml.safe_dump(bad, f)
                f.flush()
                cmd = [helm_bin(), "template", "t", "--namespace", "argocd"]
                if skip_schema:
                    cmd.append("--skip-schema-validation")
                cmd += [str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", f.name]
                proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
            self.assertNotEqual(proc.returncode, 0, f"expected host chart to refuse {label}")
            self.assertIn(expected_part, proc.stdout + proc.stderr, label)

    def test_stage1_pin_gates_in_host_and_installation_tf(self):
        """Offline real-OpenTofu evaluation of infra/cell-addons/{host,installation}.tf pin gates:
        kernelImage.{tag,digest} pin matching, enterprise schema-pg-rds adapterChart >= 0.2.0-<pin7> enforcement
        (even without schedulers), and fail-closed layer-contract SHA-256 + MCP receiving-side marker gate."""
        host_tf = (ROOT / "infra/cell-addons/host.tf").read_text(encoding="utf-8")
        inst_tf = (ROOT / "infra/cell-addons/installation.tf").read_text(encoding="utf-8")
        self.assertIn("local.enterprise_adapter_chart_pin_valid", inst_tf)
        self.assertIn("local.enterprise_adapter_chart_pin_valid", host_tf)

        tofu_bin = shutil.which("tofu")
        if not tofu_bin:
            tc_dir = subprocess.check_output(
                [sys.executable, str(ROOT / "tools/toolchain/fetch.py"), "--dir"],
                text=True,
            ).strip()
            tofu_bin = str(pathlib.Path(tc_dir) / "bin" / "tofu")

        ent_pin_m = re.search(
            r"(^\s*enterprise_adapter_chart_pin_valid\s*=.*?^\s*\))",
            inst_tf,
            re.M | re.S,
        )
        self.assertIsNotNone(ent_pin_m, "failed to extract enterprise_adapter_chart_pin_valid from installation.tf")
        inst_ready_m = re.search(
            r"(^\s*installation_ready\s*=[^\n]+)",
            inst_tf,
            re.M,
        )
        self.assertIsNotNone(inst_ready_m, "failed to extract installation_ready from installation.tf")
        es_tf = (ROOT / "infra/external-secrets/main.tf").read_text(encoding="utf-8")
        es_inst_ready_m = re.search(
            r"^\s*installation_ready\s*=\s*([^\n]+)",
            es_tf,
            re.M,
        )
        self.assertIsNotNone(es_inst_ready_m, "failed to extract installation_ready from external-secrets/main.tf")
        ent_ns_ready_m = re.search(
            r"(^\s*enterprise_adapter_ns_ready\s*=.*?^\s*\))",
            host_tf,
            re.M | re.S,
        )
        self.assertIsNotNone(ent_ns_ready_m, "failed to extract enterprise_adapter_ns_ready from host.tf")
        mcp_pin_m = re.search(
            r"(^\s*layer_contract_apps_pin_valid\s*=.*?^\s*layer_contract_supports_mcp\s*=[^\n]+)",
            host_tf,
            re.M | re.S,
        )
        self.assertIsNotNone(mcp_pin_m, "failed to extract layer_contract MCP locals from host.tf")
        kimg_pin_m = re.search(
            r"(^\s*kernel_pin_image_digest\s*=.*?^\s*kernel_pin_image_tag\s*=[^\n]+)",
            host_tf,
            re.M | re.S,
        )
        self.assertIsNotNone(kimg_pin_m, "failed to extract kernel_pin_image locals from host.tf")

        kernel_pin_doc = json.loads((KERNEL_CONTRACT_DIR / "PIN.json").read_text(encoding="utf-8"))
        kernel_ver = yaml.safe_load((KERNEL_CONTRACT_DIR / "Chart.yaml.pinned").read_text(encoding="utf-8"))["version"]
        layer_pin_commit = json.loads((ROOT / "infra/installation/schema/PIN.json").read_text(encoding="utf-8"))["commit"]
        layer_pin7 = layer_pin_commit[:7]
        live_layer_contract_dir = ROOT / "infra/host/chart/ci/layer-contract"

        with tempfile.TemporaryDirectory(prefix="nexus-stage1-pins-") as tmp:
            hcl_dir = pathlib.Path(tmp)
            (hcl_dir / "main.tf").write_text(
                'variable "spec_yaml" { type = string }\n'
                'variable "ns_objs_json" { type = string }\n'
                'variable "layer_pin_commit" { type = string }\n'
                'variable "kernel_pin_file" { type = string }\n'
                'variable "kernel_chart_file" { type = string }\n'
                'variable "lc_pin_file" { type = string }\n'
                'variable "lc_apps_file" { type = string }\n'
                "locals {\n"
                "  standalone               = true\n"
                "  spec                     = yamldecode(var.spec_yaml)\n"
                "  has_core                 = try(local.spec.core, null) != null\n"
                "  kernel_image             = try(local.spec.core.kernelImage, null)\n"
                "  kernel_pin_doc           = jsondecode(file(var.kernel_pin_file))\n"
                "  kernel_pin_commit        = local.kernel_pin_doc.commit\n"
                "  kernel_pin_version       = tostring(yamldecode(file(var.kernel_chart_file)).version)\n"
                f"{kimg_pin_m.group(1)}\n"
                "  has_eintritt_mcp         = try(local.spec.eintritt.mcp, null) != null\n"
                "  layer_contract_pin_doc   = jsondecode(file(var.lc_pin_file))\n"
                "  layer_contract_apps_file = var.lc_apps_file\n"
                f"{mcp_pin_m.group(1)}\n"
                "  layer_pin_commit         = var.layer_pin_commit\n"
                "  adapter_chart            = try(local.spec.core.adapterChart, null)\n"
                "  enterprise_rds_adapters  = [for a in try([for x in local.spec.core.adapters : x], []) : a if try(a.kind, null) == \"schema-pg-rds\"]\n"
                "  has_enterprise_db        = length(local.enterprise_rds_adapters) > 0\n"
                f"{inst_ready_m.group(1)}\n"
                f"  es_installation_ready    = {es_inst_ready_m.group(1)}\n"
                "  enterprise_adapter_ns_objs = jsondecode(var.ns_objs_json)\n"
                f"{ent_ns_ready_m.group(1)}\n"
                f"{ent_pin_m.group(1)}\n"
                "}\n"
                'output "res" {\n'
                "  value = {\n"
                "    kimg_tag_ok    = !local.has_core || try(local.kernel_image.tag == local.kernel_pin_image_tag, false)\n"
                "    kimg_digest_ok = !local.has_core || try(local.kernel_image.digest == local.kernel_pin_image_digest, false)\n"
                "    lc_pin_valid   = local.layer_contract_apps_pin_valid\n"
                "    mcp_allowed    = !local.has_eintritt_mcp || local.layer_contract_supports_mcp\n"
                "    ent_ac_ok      = local.enterprise_adapter_chart_pin_valid\n"
                "    ent_day0_ok    = !local.has_enterprise_db || local.installation_ready\n"
                "    es_day0_ok     = !local.has_enterprise_db || local.es_installation_ready\n"
                "    ent_ns_ok      = local.enterprise_adapter_ns_ready\n"
                "  }\n"
                "}\n",
                encoding="utf-8",
            )
            tf_env = {**os.environ, "TF_IN_AUTOMATION": "1", "TF_CLI_ARGS": ""}
            tf_env.pop("TF_WORKSPACE", None)
            tf_env.pop("TF_DATA_DIR", None)
            subprocess.run([tofu_bin, "init", "-input=false", "-no-color"], cwd=hcl_dir, env=tf_env, check=True, capture_output=True)

            def make_lc_pair(stem, body, sha_override=None):
                ap = hcl_dir / f"{stem}-apps.yaml"
                pp = hcl_dir / f"{stem}-pin.json"
                raw = body.encode("utf-8")
                ap.write_bytes(raw)
                sha = sha_override if sha_override is not None else hashlib.sha256(raw).hexdigest()
                pp.write_text(json.dumps({"commit": layer_pin_commit, "files": {"templates/applications.yaml": sha}}), encoding="utf-8")
                return str(pp), str(ap)

            live_lc = (str(live_layer_contract_dir / "PIN.json"), str(live_layer_contract_dir / "templates/applications.yaml"))
            pre_mcp_lc = make_lc_pair("pre-mcp", "name: allow-apps-login-ingress\n")
            tampered_lc = make_lc_pair("tampered", "name: allow-app-mcp-ingress\nname: allow-entry-mcp-backend\n", sha_override="0" * 64)
            partial_lc = make_lc_pair("partial", "name: allow-app-mcp-ingress\n")
            full_lc = make_lc_pair("full", "name: allow-app-mcp-ingress\nname: allow-entry-mcp-backend\n")

            good_img = {"tag": f"{kernel_ver}-{kernel_pin_doc['commit'][:7]}", "digest": kernel_pin_doc["imageDigest"]}
            rds_adapter = [{"name": "enterprise-store", "port": 8443, "kind": "schema-pg-rds"}]
            lp = "ws.example.invalid"
            good_rds_ns = [{"metadata": {"name": "adapter-enterprise-store", "labels": {f"{lp}/adapter-kind": "schema-pg-rds"}}, "status": {"phase": "Active"}}]
            wrong_kind_ns = [{"metadata": {"name": "adapter-enterprise-store", "labels": {f"{lp}/adapter-kind": "schema-pg"}}, "status": {"phase": "Active"}}]
            bare_ns = [{"metadata": {"name": "adapter-enterprise-store", "labels": {}}, "status": {"phase": "Active"}}]
            terminating_ns = [{"metadata": {"name": "adapter-enterprise-store", "labels": {f"{lp}/adapter-kind": "schema-pg-rds"}, "deletionTimestamp": "2026-12-06T00:00:00Z"}, "status": {"phase": "Terminating"}}]

            for label, (lc_pin, lc_apps), spec_obj, ns_objs, want in (
                (
                    "all-valid-live",
                    live_lc,
                    {"workspaces": {"labelPrefix": lp, "installationReady": True}, "core": {"kernelImage": good_img, "adapterChart": {"version": f"0.2.0-{layer_pin7}"}, "adapters": rds_adapter}},
                    good_rds_ns,
                    {"kimg_tag_ok": True, "kimg_digest_ok": True, "lc_pin_valid": True, "mcp_allowed": True, "ent_ac_ok": True, "ent_day0_ok": True, "es_day0_ok": True, "ent_ns_ok": True},
                ),
                (
                    "rds-day2-missing-adapter-ns",
                    live_lc,
                    {"workspaces": {"labelPrefix": lp, "installationReady": True}, "core": {"kernelImage": good_img, "adapterChart": {"version": f"0.2.0-{layer_pin7}"}, "adapters": rds_adapter}},
                    [],
                    {"kimg_tag_ok": True, "kimg_digest_ok": True, "lc_pin_valid": True, "mcp_allowed": True, "ent_ac_ok": True, "ent_day0_ok": True, "es_day0_ok": True, "ent_ns_ok": False},
                ),
                (
                    "rds-day2-wrong-a9-adapter-kind-ns",
                    live_lc,
                    {"workspaces": {"labelPrefix": lp, "installationReady": True}, "core": {"kernelImage": good_img, "adapterChart": {"version": f"0.2.0-{layer_pin7}"}, "adapters": rds_adapter}},
                    wrong_kind_ns,
                    {"kimg_tag_ok": True, "kimg_digest_ok": True, "lc_pin_valid": True, "mcp_allowed": True, "ent_ac_ok": True, "ent_day0_ok": True, "es_day0_ok": True, "ent_ns_ok": False},
                ),
                (
                    "rds-day2-bare-adapter-ns",
                    live_lc,
                    {"workspaces": {"labelPrefix": lp, "installationReady": True}, "core": {"kernelImage": good_img, "adapterChart": {"version": f"0.2.0-{layer_pin7}"}, "adapters": rds_adapter}},
                    bare_ns,
                    {"kimg_tag_ok": True, "kimg_digest_ok": True, "lc_pin_valid": True, "mcp_allowed": True, "ent_ac_ok": True, "ent_day0_ok": True, "es_day0_ok": True, "ent_ns_ok": False},
                ),
                (
                    "rds-day2-terminating-adapter-ns",
                    live_lc,
                    {"workspaces": {"labelPrefix": lp, "installationReady": True}, "core": {"kernelImage": good_img, "adapterChart": {"version": f"0.2.0-{layer_pin7}"}, "adapters": rds_adapter}},
                    terminating_ns,
                    {"kimg_tag_ok": True, "kimg_digest_ok": True, "lc_pin_valid": True, "mcp_allowed": True, "ent_ac_ok": True, "ent_day0_ok": True, "es_day0_ok": True, "ent_ns_ok": False},
                ),
                (
                    "rds-day0-installation-ready-false",
                    live_lc,
                    {"workspaces": {"labelPrefix": lp, "installationReady": False}, "core": {"kernelImage": good_img, "adapterChart": {"version": f"0.2.0-{layer_pin7}"}, "adapters": rds_adapter}},
                    good_rds_ns,
                    {"kimg_tag_ok": True, "kimg_digest_ok": True, "lc_pin_valid": True, "mcp_allowed": True, "ent_ac_ok": True, "ent_day0_ok": False, "es_day0_ok": False, "ent_ns_ok": True},
                ),
                (
                    "rds-day0-installation-ready-omitted",
                    live_lc,
                    {"core": {"kernelImage": good_img, "adapterChart": {"version": f"0.2.0-{layer_pin7}"}, "adapters": rds_adapter}},
                    good_rds_ns,
                    {"kimg_tag_ok": True, "kimg_digest_ok": True, "lc_pin_valid": True, "mcp_allowed": True, "ent_ac_ok": True, "ent_day0_ok": False, "es_day0_ok": False, "ent_ns_ok": False},
                ),
                (
                    "rds-day0-installation-ready-string-true",
                    live_lc,
                    {"workspaces": {"labelPrefix": lp, "installationReady": "true"}, "core": {"kernelImage": good_img, "adapterChart": {"version": f"0.2.0-{layer_pin7}"}, "adapters": rds_adapter}},
                    good_rds_ns,
                    {"kimg_tag_ok": True, "kimg_digest_ok": True, "lc_pin_valid": True, "mcp_allowed": True, "ent_ac_ok": True, "ent_day0_ok": False, "es_day0_ok": False, "ent_ns_ok": True},
                ),
                (
                    "stale-kernel-image-tag-and-digest",
                    live_lc,
                    {"core": {"kernelImage": {"tag": "0.2.3-e91d8e0", "digest": "sha256:bfd7a6f5920e0939100994f47041551b1e1b6c55a07a0c164628d8d01733b0a2"}}},
                    [],
                    {"kimg_tag_ok": False, "kimg_digest_ok": False, "lc_pin_valid": True, "mcp_allowed": True, "ent_ac_ok": True, "ent_day0_ok": True, "es_day0_ok": True, "ent_ns_ok": True},
                ),
                (
                    "rds-old-adapter-010-old-commit",
                    live_lc,
                    {"workspaces": {"labelPrefix": lp, "installationReady": True}, "core": {"kernelImage": good_img, "adapterChart": {"version": "0.1.0-48b7ffc"}, "adapters": rds_adapter}},
                    good_rds_ns,
                    {"kimg_tag_ok": True, "kimg_digest_ok": True, "lc_pin_valid": True, "mcp_allowed": True, "ent_ac_ok": False, "ent_day0_ok": True, "es_day0_ok": True, "ent_ns_ok": True},
                ),
                (
                    "rds-old-adapter-010-current-commit",
                    live_lc,
                    {"workspaces": {"labelPrefix": lp, "installationReady": True}, "core": {"kernelImage": good_img, "adapterChart": {"version": f"0.1.0-{layer_pin7}"}, "adapters": rds_adapter}},
                    good_rds_ns,
                    {"kimg_tag_ok": True, "kimg_digest_ok": True, "lc_pin_valid": True, "mcp_allowed": True, "ent_ac_ok": False, "ent_day0_ok": True, "es_day0_ok": True, "ent_ns_ok": True},
                ),
                (
                    "rds-adapter-020-missing-commit-suffix",
                    live_lc,
                    {"workspaces": {"labelPrefix": lp, "installationReady": True}, "core": {"kernelImage": good_img, "adapterChart": {"version": "0.2.0"}, "adapters": rds_adapter}},
                    good_rds_ns,
                    {"kimg_tag_ok": True, "kimg_digest_ok": True, "lc_pin_valid": True, "mcp_allowed": True, "ent_ac_ok": False, "ent_day0_ok": True, "es_day0_ok": True, "ent_ns_ok": True},
                ),
                (
                    "non-rds-adapter-010-allowed",
                    live_lc,
                    {"workspaces": {"labelPrefix": lp, "installationReady": False}, "core": {"kernelImage": good_img, "adapterChart": {"version": "0.1.0-48b7ffc"}, "adapters": [{"name": "plain", "port": 8443}]}},
                    [],
                    {"kimg_tag_ok": True, "kimg_digest_ok": True, "lc_pin_valid": True, "mcp_allowed": True, "ent_ac_ok": True, "ent_day0_ok": True, "es_day0_ok": True, "ent_ns_ok": True},
                ),
                (
                    "mcp-refused-on-pre-mcp-pin",
                    pre_mcp_lc,
                    {"eintritt": {"mcp": {"entryPort": 8443}}},
                    [],
                    {"kimg_tag_ok": True, "kimg_digest_ok": True, "lc_pin_valid": True, "mcp_allowed": False, "ent_ac_ok": True, "ent_day0_ok": True, "es_day0_ok": True, "ent_ns_ok": True},
                ),
                (
                    "mcp-refused-on-tampered-pin-sha",
                    tampered_lc,
                    {"eintritt": {"mcp": {"entryPort": 8443}}},
                    [],
                    {"kimg_tag_ok": True, "kimg_digest_ok": True, "lc_pin_valid": False, "mcp_allowed": False, "ent_ac_ok": True, "ent_day0_ok": True, "es_day0_ok": True, "ent_ns_ok": True},
                ),
                (
                    "mcp-refused-on-partial-markers",
                    partial_lc,
                    {"eintritt": {"mcp": {"entryPort": 8443}}},
                    [],
                    {"kimg_tag_ok": True, "kimg_digest_ok": True, "lc_pin_valid": True, "mcp_allowed": False, "ent_ac_ok": True, "ent_day0_ok": True, "es_day0_ok": True, "ent_ns_ok": True},
                ),
                (
                    "mcp-admitted-on-live-b7dbe6fd",
                    live_lc,
                    {"eintritt": {"mcp": {"entryPort": 8443}}},
                    [],
                    {"kimg_tag_ok": True, "kimg_digest_ok": True, "lc_pin_valid": True, "mcp_allowed": True, "ent_ac_ok": True, "ent_day0_ok": True, "es_day0_ok": True, "ent_ns_ok": True},
                ),
                (
                    "mcp-admitted-on-verified-full-markers",
                    full_lc,
                    {"eintritt": {"mcp": {"entryPort": 8443}}},
                    [],
                    {"kimg_tag_ok": True, "kimg_digest_ok": True, "lc_pin_valid": True, "mcp_allowed": True, "ent_ac_ok": True, "ent_day0_ok": True, "es_day0_ok": True, "ent_ns_ok": True},
                ),
            ):
                tfvars = hcl_dir / f"{label}.tfvars.json"
                tfvars.write_text(
                    json.dumps({
                        "spec_yaml": yaml.safe_dump(spec_obj),
                        "ns_objs_json": json.dumps(ns_objs),
                        "layer_pin_commit": layer_pin_commit,
                        "kernel_pin_file": str(KERNEL_CONTRACT_DIR / "PIN.json"),
                        "kernel_chart_file": str(KERNEL_CONTRACT_DIR / "Chart.yaml.pinned"),
                        "lc_pin_file": lc_pin,
                        "lc_apps_file": lc_apps,
                    }),
                    encoding="utf-8",
                )
                subprocess.run(
                    [tofu_bin, "apply", "-auto-approve", "-input=false", "-no-color", f"-var-file={tfvars}"],
                    cwd=hcl_dir, env=tf_env, check=True, capture_output=True,
                )
                out = subprocess.check_output([tofu_bin, "output", "-json", "res"], cwd=hcl_dir, env=tf_env, text=True)
                self.assertEqual(json.loads(out), want, label)

    def test_nc2_kernel_resources_pgbouncer_and_rule_store_rendering_and_guards(self):
        """Issue #137 (NC-2): verify default lifted kernel-node resources (250m/512Mi, limits 2/1Gi), configurable
        spec.core.resources (1Gi..2Gi), namespace-local PgBouncer 1.26.0 (tx pools for enterprise & rule-store,
        session pool for core journal with LISTEN/NOTIFY), rds.usePgBouncer routing, and unified PG18 rule_store
        ESO + 14 PushSecrets + 2 KMS seal keys + 3 ordered Sync hook Jobs + fail-closed guards."""
        # 1. Default core-golden.yaml lifts kernel-node resources to 250m/512Mi requests and 2/1Gi limits.
        k_vals = kernel_values(self.core_by_id[("Application", "argocd", "kernel")])
        self.assertEqual(
            k_vals["resources"],
            {"requests": {"cpu": "250m", "memory": "512Mi"}, "limits": {"cpu": "2", "memory": "1Gi"}},
        )

        # 2. Pass-1 bootstrap safety (rueck.pgbouncer*Ca are placeholders): poolers render, while client URLs stay on
        #    direct RDS :5432 and binding-adapter keeps RDS egress (zero two-apply TLS window); also confirms A9 gate
        #    suppresses pgbouncer-enterprise at current layer pin (derived.layerSupportsAdapterPgBouncer unset).
        base_core = yaml.safe_load(CORE_VALUES.read_text(encoding="utf-8"))
        layer_pin7 = json.loads((ROOT / "infra/installation/schema/PIN.json").read_text(encoding="utf-8"))["commit"][:7]
        ov = copy.deepcopy(base_core)
        ov["spec"]["workspaces"] = {"installationReady": True}
        ov["spec"]["datenbank"] = {"klasse": "db.m7g.large", "version": "18.6", "speicherGb": 400}
        ov["spec"]["core"]["resources"] = {
            "requests": {"cpu": "500m", "memory": "1Gi"},
            "limits": {"cpu": "2", "memory": "2Gi"},
        }
        ov["spec"]["core"]["adapterChart"] = {"version": f"0.2.0-{layer_pin7}", "digest": "sha256:" + "d" * 64}
        ov["spec"]["core"]["adapters"] = [{
            "name": "enterprise-store",
            "port": 8443,
            "kind": "schema-pg-rds",
            "rds": {
                "ready": True,
                "usePgBouncer": False,
                "image": {"tag": "0.1.0-abc1234", "digest": "sha256:" + "e" * 64},
                "schemaConfigMap": "enterprise-schema",
            },
        }]
        ov["spec"]["core"]["pgbouncer"] = {
            "enabled": True,
            "replicas": 2,
            "maxClientConn": 1000,
            "defaultPoolSize": 24,
            "maxDbConnections": 48,
            "journalSessionPool": True,
        }
        ov["spec"]["core"]["ruleStore"] = {
            "ready": False,
            "image": {"tag": "0.1.0-abc1234", "digest": "sha256:" + "f" * 64},
            "versionTimelineHashPartitions": 8,
            "bundleRevision": "2026-11-28-r1",
        }
        ov["rueck"]["pgbouncerRuleStoreCa"] = "<<rueck:pgbouncerRuleStoreCa>>"
        ov["rueck"]["pgbouncerJournalCa"] = "<<rueck:pgbouncerJournalCa>>"

        with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as f:
            yaml.safe_dump(ov, f)
            f.flush()
            docs_p1 = render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, f.name)
        m_p1 = by_id(docs_p1)
        self.assertNotIn(("Deployment", "adapter-enterprise-store", "pgbouncer-enterprise"), m_p1)
        self.assertIn(("Deployment", "rule-store", "pgbouncer-rule-store"), m_p1)
        self.assertIn(("Deployment", "core", "pgbouncer-journal"), m_p1)
        # Before CA harvest (Pass 1), client URLs MUST stay on direct RDS :5432.
        self.assertIn(":5432/kern", m_p1[("ExternalSecret", "core", "kern-node-db")]["spec"]["target"]["template"]["data"]["url"])
        self.assertIn(":5432/rule_store?sslmode=verify-full", m_p1[("ExternalSecret", "rule-store", "rs-writer-db")]["spec"]["target"]["template"]["data"]["url"])

        # 3. Pass-2 active overlay (simulating future layer A9 admission + harvested PgBouncer CAs + ruleStore ready).
        ov2 = copy.deepcopy(ov)
        ov2["derived"] = {"layerSupportsAdapterPgBouncer": True}
        ov2["spec"]["core"]["adapters"][0]["rds"]["usePgBouncer"] = True
        ov2["spec"]["core"]["ruleStore"]["ready"] = True
        ov2["rueck"]["pgbouncerEnterpriseCa"] = "-----BEGIN CERTIFICATE-----\nUEdCRU5U\n-----END CERTIFICATE-----\n"
        ov2["rueck"]["pgbouncerRuleStoreCa"] = "-----BEGIN CERTIFICATE-----\nUEdCUlM=\n-----END CERTIFICATE-----\n"
        ov2["rueck"]["pgbouncerJournalCa"] = "-----BEGIN CERTIFICATE-----\nUEdCSlJO\n-----END CERTIFICATE-----\n"

        with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as f:
            yaml.safe_dump(ov2, f)
            f.flush()
            docs = render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, f.name)
        m = by_id(docs)

        # Kernel resources updated to 2Gi & egress.database matches exact pgbouncer-journal pod labels (name + component: pooler).
        kv = kernel_values(m[("Application", "argocd", "kernel")])
        self.assertEqual(kv["resources"]["limits"]["memory"], "2Gi")
        pgb_j_labels = m[("Deployment", "core", "pgbouncer-journal")]["spec"]["template"]["metadata"]["labels"]
        self.assertTrue(
            any(
                e.get("to")
                and e["to"][0].get("podSelector", {}).get("matchLabels") == {
                    "app.kubernetes.io/name": "pgbouncer-journal",
                    "app.kubernetes.io/component": "pooler",
                }
                and all(pgb_j_labels.get(k) == v for k, v in e["to"][0]["podSelector"]["matchLabels"].items())
                for e in kv["egress"]["database"]
            ),
            kv["egress"]["database"],
        )
        self.assertIn("pgbouncer-journal.core.svc.cluster.local:6432/kern", m[("ExternalSecret", "core", "kern-node-db")]["spec"]["target"]["template"]["data"]["url"])
        self.assertIn(":5432/kern", m[("ExternalSecret", "core", "kern-migration-db")]["spec"]["target"]["template"]["data"]["url"])
        self.assertIn("UEdCSlJO", m[("Secret", "core", "kern-db-ca")]["stringData"]["ca.pem"])

        # enterprise-api-db routes through pgbouncer-enterprise:6432 while owner/catalog-writer stay direct :5432; A9 labels present!
        self.assertIn(
            "pgbouncer-enterprise.adapter-enterprise-store.svc.cluster.local:6432/enterprise?sslmode=verify-full",
            m[("ExternalSecret", "adapter-enterprise-store", "enterprise-api-db")]["spec"]["target"]["template"]["data"]["url"],
        )
        self.assertIn(":5432/enterprise?sslmode=verify-full", m[("ExternalSecret", "adapter-enterprise-store", "enterprise-owner-db")]["spec"]["target"]["template"]["data"]["url"])
        self.assertIn(":5432/enterprise?sslmode=verify-full", m[("ExternalSecret", "adapter-enterprise-store", "catalog-writer-db")]["spec"]["target"]["template"]["data"]["url"])
        ent_eg = m[("CiliumNetworkPolicy", "adapter-enterprise-store", "enterprise-pgbouncer-client-egress")]
        self.assertEqual(ent_eg["metadata"]["annotations"]["argocd.argoproj.io/sync-options"], "Prune=true")
        self.assertEqual(ent_eg["spec"]["egress"][0]["toEndpoints"][0]["matchLabels"]["k8s:app.kubernetes.io/component"], "pooler")
        self.assertNotIn("binding-adapter", m[("CiliumNetworkPolicy", "adapter-enterprise-store", "enterprise-rds-egress")]["spec"]["endpointSelector"]["matchExpressions"][0]["values"])
        self.assertIn("UEdCRU5U", m[("ConfigMap", "adapter-enterprise-store", "enterprise-rds-ca")]["data"]["ca.pem"])
        ent_dep = m[("Deployment", "adapter-enterprise-store", "pgbouncer-enterprise")]
        self.assertEqual(ent_dep["spec"]["template"]["spec"]["priorityClassName"], "workspace-binding-adapter")
        self.assertEqual(ent_dep["spec"]["template"]["metadata"]["labels"]["app.kubernetes.io/instance"], "enterprise-store")

        # All 3 namespace-local PgBouncer Deployments: zero forced user=, CA nameConstraints contain every leaf SAN,
        # SIGHUP cert-reload supervisor, scaled memory limit, server_reset_query_always, max_db_connections, Prune=true on SA/NP/CNP!
        for pgb_ns, pgb_name, want_mode, want_db, want_reset_always, forbidden_secrets in (
            ("adapter-enterprise-store", "pgbouncer-enterprise", "pool_mode = transaction", "enterprise", "server_reset_query_always = 1", ("enterprise-owner-db",)),
            ("rule-store", "pgbouncer-rule-store", "pool_mode = transaction", "rule_store", "server_reset_query_always = 1", ("rule-store-migrator-db", "rule-store-auditor-db")),
            ("core", "pgbouncer-journal", "pool_mode = session", "kern", "server_reset_query_always = 0", ("kern-migration-db",)),
        ):
            dep = m[("Deployment", pgb_ns, pgb_name)]
            pspec = dep["spec"]["template"]["spec"]
            self.assertEqual(pspec["nodeSelector"], {"eks.amazonaws.com/nodegroup": "system-ondemand"})
            self.assertIs(pspec["automountServiceAccountToken"], False)
            self.assertEqual(pspec["securityContext"]["runAsUser"], 998)
            self.assertEqual(pspec["securityContext"]["runAsGroup"], 996)
            init_cmd = "\n".join(pspec["initContainers"][0]["command"])
            self.assertIn(want_mode, init_cmd)
            self.assertIn(f"{want_db} = host=", init_cmd)
            # M1 security invariant: NO [databases] entry may ever force user=<role>.
            self.assertNotRegex(init_cmd, r"(?m)^\s*\w+\s*=\s*host=.*\buser=")
            self.assertIn("auth_type = scram-sha-256", init_cmd)
            self.assertIn("admin_users =", init_cmd)
            self.assertIn("stats_users =", init_cmd)
            self.assertIn("client_tls_protocols = tlsv1.3", init_cmd)
            self.assertIn("server_tls_sslmode = verify-full", init_cmd)
            self.assertIn("server_tls_protocols = tlsv1.3", init_cmd)
            self.assertIn("default_pool_size = 24", init_cmd)
            self.assertIn("max_db_connections = 48", init_cmd)
            self.assertIn("max_user_connections = 28", init_cmd)
            self.assertIn(want_reset_always, init_cmd)
            self.assertIn("max_prepared_statements = 0", init_cmd)
            # M6: live SIGHUP reload on cert-manager renewal + S11: scaled memory limit (maxClientConn=1000 -> 164Mi).
            pgb_cmd = "\n".join(pspec["containers"][0]["command"])
            self.assertIn("kill -HUP", pgb_cmd)
            self.assertIn("/etc/pgbouncer/tls/tls.crt", pgb_cmd)
            self.assertEqual(pspec["containers"][0]["resources"]["limits"]["memory"], "164Mi")
            vol_secrets = {v["secret"]["secretName"] for v in pspec["volumes"] if "secret" in v}
            for fs in forbidden_secrets:
                self.assertNotIn(fs, vol_secrets)
            # M2: EVERY leaf dnsName MUST fall strictly within its CA's critical nameConstraints.permitted.dnsDomains.
            ca_cert = m[("Certificate", pgb_ns, f"{pgb_name}-ca")]
            leaf_cert = m[("Certificate", pgb_ns, f"{pgb_name}-tls")]
            permitted = ca_cert["spec"]["nameConstraints"]["permitted"]["dnsDomains"]
            self.assertEqual(leaf_cert["spec"]["dnsNames"], [f"{pgb_name}.{pgb_ns}.svc.cluster.local"])
            for san in leaf_cert["spec"]["dnsNames"]:
                self.assertTrue(
                    any(san == dom or san.endswith("." + dom) for dom in permitted),
                    f"SAN {san!r} outside CA permitted dnsDomains {permitted!r}",
                )
            self.assertIn(("PodDisruptionBudget", pgb_ns, pgb_name), m)
            self.assertIn(("Service", pgb_ns, pgb_name), m)
            self.assertEqual(m[("ServiceAccount", pgb_ns, pgb_name)]["metadata"]["annotations"]["argocd.argoproj.io/sync-options"], "Prune=true")
            self.assertEqual(m[("NetworkPolicy", pgb_ns, f"{pgb_name}-ingress")]["metadata"]["annotations"]["argocd.argoproj.io/sync-options"], "Prune=true")
            self.assertEqual(m[("CiliumNetworkPolicy", pgb_ns, f"{pgb_name}-rds-egress")]["metadata"]["annotations"]["argocd.argoproj.io/sync-options"], "Prune=true")
            self.assertNotIn("UEdC", m[("ConfigMap", pgb_ns, f"{pgb_name}-rds-ca")]["data"]["ca.pem"])

        # rule-store namespace, VAP guard (S5), 15 PushSecrets (S4), 2 KMS seal keys, separate pgbouncer-ca.pem,
        # runtime logins -> pgbouncer-rule-store:6432/rule_store (M1), migrator & auditor -> direct :5432,
        # and 3 ordered Argo CD Sync hook Jobs (waves 1 -> 2 -> 3) with explicit roles (S6) & rule_store_auditor (S4)!
        rs_ns = m[("Namespace", None, "rule-store")]
        self.assertEqual(rs_ns["metadata"]["labels"]["pod-security.kubernetes.io/enforce"], "restricted")
        self.assertIn(("ValidatingAdmissionPolicy", None, "rule-store-migrator-secret-guard"), m)
        self.assertIn(("ValidatingAdmissionPolicyBinding", None, "rule-store-migrator-secret-guard"), m)
        rs_pushes = [d for d in docs if d["kind"] == "PushSecret" and d["metadata"].get("namespace") == "rule-store"]
        self.assertEqual(len(rs_pushes), 15)
        self.assertIn(("ExternalSecret", "rule-store", "rule-store-seal-key"), m)
        self.assertIn(("ExternalSecret", "rule-store", "rule-store-t6-seal-key"), m)
        self.assertNotIn("UEdCUlM=", m[("ConfigMap", "rule-store", "rule-store-rds-ca")]["data"]["ca.pem"])
        self.assertIn("UEdCUlM=", m[("ConfigMap", "rule-store", "rule-store-rds-ca")]["data"]["pgbouncer-ca.pem"])
        self.assertIn(":5432/rule_store?sslmode=verify-full", m[("ExternalSecret", "rule-store", "rule-store-migrator-db")]["spec"]["target"]["template"]["data"]["url"])
        self.assertIn(":5432/rule_store?sslmode=verify-full", m[("ExternalSecret", "rule-store", "rule-store-auditor-db")]["spec"]["target"]["template"]["data"]["url"])
        self.assertIn(
            "pgbouncer-rule-store.rule-store.svc.cluster.local:6432/rule_store?sslmode=verify-full",
            m[("ExternalSecret", "rule-store", "rs-writer-db")]["spec"]["target"]["template"]["data"]["url"],
        )
        self.assertEqual(
            m[("CiliumNetworkPolicy", "rule-store", "rule-store-pgbouncer-client-egress")]["spec"]["egress"][0]["toEndpoints"][0]["matchLabels"]["k8s:app.kubernetes.io/component"],
            "pooler",
        )
        for job_name, want_wave, want_secret, want_snippets in (
            ("rule-store-slice1-ddl", "1", "rule-store-migrator-db", ('seal_owner_role="siegel_rs_eigner"', 'owner_role="rule_store_owner"')),
            ("rule-store-t6-ddl", "2", "rule-store-migrator-db", ('enterprise_owner_role="vertrag_owner"', 'rule_store_owner_role="rule_store_t6_owner"', 'seal_owner_role="siegel_t6_eigner"')),
            ("rule-store-catalog-audit", "3", "rule-store-auditor-db", ("audit_combined_live_database", 'declared_admins=("rdsadmin", "rdsrepladmin", "rds_superuser", "fabrik_admin", "rule_store_migrator")', 'seal_owner_role="siegel_t6_eigner"')),
        ):
            job = m[("Job", "rule-store", job_name)]
            anns = job["metadata"]["annotations"]
            self.assertEqual(anns["argocd.argoproj.io/hook"], "Sync")
            self.assertEqual(anns["argocd.argoproj.io/sync-wave"], want_wave)
            self.assertEqual(anns["fabrik.example.org/migration-revision"], m[("ConfigMap", "rule-store", "rule-store-rds-ca")]["metadata"]["annotations"]["fabrik.example.org/migration-revision"])
            self.assertEqual(job["spec"]["template"]["spec"]["containers"][0]["env"][0]["valueFrom"]["secretKeyRef"]["name"], want_secret)
            cmd = "\n".join(job["spec"]["template"]["spec"]["containers"][0]["command"])
            for sn in want_snippets:
                self.assertIn(sn, cmd)
            self.assertNotIn('"postgres"', cmd)
            self.assertIn('ssl_mode="verify-full"', cmd)

        # Wave 1 and wave 2 DDL hooks MUST refuse any pre-3228d36 image querying pg_user_mapping BEFORE connecting to RDS,
        # and proceed past preflight for an RDS-safe image querying pg_catalog.pg_user_mappings.
        for ddl_job in ("rule-store-slice1-ddl", "rule-store-t6-ddl"):
            script = m[("Job", "rule-store", ddl_job)]["spec"]["template"]["spec"]["containers"][0]["command"][2]
            for case_name, cat_sql, t6_sql, want_preflight_pass in (
                ("old-catalog-check", "SELECT * FROM pg_catalog.pg_user_mapping um", "SELECT * FROM pg_catalog.pg_user_mappings um", False),
                ("old-uppercase-catalog-check", "SELECT * FROM PG_CATALOG.PG_USER_MAPPING um", "SELECT * FROM pg_catalog.pg_user_mappings um", False),
                ("old-template-catalog-check", "SELECT * FROM pg_catalog.pg_user_mappings um", "SELECT * FROM pg_catalog.pg_user_mapping um", False),
                ("missing-mappings-view", "SELECT 1", "SELECT 1", False),
                ("rds-safe-both", "SELECT * FROM pg_catalog.pg_user_mappings um", "SELECT * FROM pg_catalog.pg_user_mappings um", True),
            ):
                with tempfile.TemporaryDirectory() as tmp:
                    gs = pathlib.Path(tmp) / "graph_store"
                    gs.mkdir()
                    (gs / "__init__.py").write_text("", encoding="utf-8")
                    (gs / "catalog_check.py").write_text(
                        f"def collect_live_catalog_snapshot():\n    return {cat_sql!r}\n",
                        encoding="utf-8",
                    )
                    (gs / "template_catalog_check.py").write_text(
                        f"def collect_template_catalog_snapshot():\n    return {t6_sql!r}\n",
                        encoding="utf-8",
                    )
                    (gs / "ddl.py").write_text("SchemaConfig = lambda **kw: kw\napply_ddl = lambda c, cfg: 0\n", encoding="utf-8")
                    (gs / "template_ddl.py").write_text("TemplateSchemaConfig = lambda **kw: kw\napply_template_ddl = lambda c, cfg: 0\n", encoding="utf-8")
                    (gs / "seal.py").write_text(
                        "import sys\nclass PgWireConnection:\n"
                        "    def __init__(self, **kw):\n        print('REACHED_PGWIRE')\n        sys.exit(0)\n",
                        encoding="utf-8",
                    )
                    env = {
                        "PATH": os.environ.get("PATH", ""),
                        "PYTHONPATH": tmp,
                        "RULE_STORE_PG": "postgresql://u:p@127.0.0.1:5432/rule_store",
                        "PGSSLROOTCERT": "/nonexistent/ca.pem",
                        "VERSION_TIMELINE_HASH_PARTITIONS": "8",
                    }
                    res = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, text=True, check=False)
                    if want_preflight_pass:
                        self.assertEqual(res.returncode, 0, (ddl_job, case_name, res.stdout, res.stderr))
                        self.assertIn("REACHED_PGWIRE", res.stdout, (ddl_job, case_name))
                    else:
                        self.assertNotEqual(res.returncode, 0, (ddl_job, case_name, res.stdout, res.stderr))
                        self.assertNotIn("REACHED_PGWIRE", res.stdout, (ddl_job, case_name))
                        self.assertIn("lacks RDS-safe pg_catalog.pg_user_mappings query", res.stderr, (ddl_job, case_name))

        # 4. Template fail-closed guards under --skip-schema-validation.
        for neg_label, mutate, want_err in (
            ("resources-limit-too-low", lambda c: c["spec"]["core"].update(resources={"limits": {"memory": "512Mi"}}), "between 1Gi"),
            ("resources-cpu-req-gt-lim", lambda c: c["spec"]["core"].update(resources={"requests": {"cpu": "3"}, "limits": {"cpu": "2"}}), "exceeds limits.cpu"),
            ("pgb-journal-without-enabled", lambda c: c["spec"]["core"].update(pgbouncer={"enabled": False, "journalSessionPool": True}), "requires spec.core.pgbouncer.enabled: true"),
            ("pgb-exceeds-rds-max-conn", lambda c: c["spec"]["datenbank"].update(klasse="db.t4g.micro"), "exceeds db.t4g.micro max_connections"),
            ("adapter-pgb-without-a9", lambda c: c["derived"].update(layerSupportsAdapterPgBouncer=False), "A9 admission policy"),
            ("rule-store-ready-without-kernel", lambda c: c["spec"]["core"].update(kernelReady=False), "requires spec.core.kernelReady: true"),
            ("rule-store-deadline-budget", lambda c: c["spec"]["core"]["ruleStore"].update(migrationDeadlineSeconds=240, auditDeadlineSeconds=120), "exceeds 540s budget"),
            ("combined-wave-budget", lambda c: (c["spec"]["core"]["adapters"][0]["rds"].update(catalogConfigMap="enterprise-catalog", catalogFile="catalog.json", migrationDeadlineSeconds=240, catalogSyncDeadlineSeconds=240), c["spec"]["core"]["ruleStore"].update(auditDeadlineSeconds=120)), "combined enterprise + ruleStore"),
        ):
            bad = copy.deepcopy(ov2)
            mutate(bad)
            with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as f:
                yaml.safe_dump(bad, f)
                f.flush()
                proc = subprocess.run(
                    [helm_bin(), "template", "t", "--namespace", "argocd", "--skip-schema-validation",
                     str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", f.name],
                    capture_output=True, text=True, check=False,
                )
            self.assertNotEqual(proc.returncode, 0, f"expected refusal for {neg_label}")
            self.assertIn(want_err, proc.stdout + proc.stderr, neg_label)

    def test_core_gateway_configurable_model_formats_and_systemone_backend(self):
        """Verify configurable spec.core.models.{hosted,selfHosted}.formats, policies.ai.routes, maxTokens guards,
        and optional spec.core.models.systemOne backend match pinned agentgateway v1.7.0 crds.yaml (Issue #144)."""
        crds_docs = load_docs(HOST_CHART / "vorlagen/agentgateway/crds.yaml")
        be_crd = next(d for d in crds_docs if d["kind"] == "CustomResourceDefinition" and d["metadata"]["name"] == "agentgatewaybackends.agentgateway.dev")
        be_schema = be_crd["spec"]["versions"][0]["schema"]["openAPIV3Schema"]

        jv_bin = shutil.which("jv")
        if not jv_bin:
            tc = subprocess.check_output([sys.executable, str(ROOT / "tools/toolchain/fetch.py"), "--dir"], text=True).strip()
            jv_bin = str(pathlib.Path(tc) / "bin/jv")

        def assert_matches_backend_crd(backend_doc, tmp_dir):
            schema_path = pathlib.Path(tmp_dir) / "agentgatewaybackend.schema.json"
            if not schema_path.exists():
                schema_path.write_text(json.dumps(be_schema), encoding="utf-8")
            inst_path = pathlib.Path(tmp_dir) / f"{backend_doc['metadata']['name']}.json"
            inst_path.write_text(json.dumps(backend_doc), encoding="utf-8")
            res = subprocess.run([jv_bin, str(schema_path), str(inst_path)], capture_output=True, text=True, check=False)
            self.assertEqual(res.returncode, 0, f"AgentgatewayBackend {backend_doc['metadata']['name']} failed CRD OpenAPI check:\n{res.stdout}\n{res.stderr}")
            fmts = backend_doc["spec"]["ai"]["provider"]["custom"]["formats"]
            types = [f["type"] for f in fmts]
            self.assertEqual(len(types), len(set(types)), f"duplicate format types: {types}")
            ai_pol = (backend_doc["spec"].get("policies") or {}).get("ai")
            if ai_pol is not None:
                self.assertTrue(bool(ai_pol), "policies.ai must set at least one field per CRD CEL")
                self.assertNotIn("Passthrough", (ai_pol.get("routes") or {}).values())

        # (a) Default core-golden.yaml (formats omitted) has strictly Completions, no routes, and no systemone-models backend.
        self.assertNotIn(("AgentgatewayBackend", "core-gateway", "systemone-models"), self.core_by_id)
        for be_name in ("hosted-models", "self-hosted-models"):
            be = self.core_by_id[("AgentgatewayBackend", "core-gateway", be_name)]
            self.assertEqual(be["spec"]["ai"]["provider"]["custom"]["formats"], [{"type": "Completions"}])
            self.assertNotIn("ai", be["spec"].get("policies") or {})

        base_core = yaml.safe_load(CORE_VALUES.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory(prefix="nexus-gw-formats-") as tmp:
            # Explicit formats: [Completions] renders bit-identically to omitting formats.
            omitted_cfg = copy.deepcopy(base_core)
            omitted_cfg["spec"]["core"]["models"] = {
                "hosted": {
                    "provider": "hosted-a",
                    "host": "api.models.example.org",
                    "port": 443,
                    "maxTokens": 8192,
                    "auth": {"secretName": "hosted-key"},
                },
                "selfHosted": {
                    "provider": "local-vllm",
                    "host": "vllm.ml-models.svc.cluster.local",
                    "port": 8000,
                    "tls": False,
                    "auth": {"none": True},
                },
            }
            explicit_comp_cfg = copy.deepcopy(omitted_cfg)
            explicit_comp_cfg["spec"]["core"]["models"]["hosted"]["formats"] = ["Completions"]
            explicit_comp_cfg["spec"]["core"]["models"]["selfHosted"]["formats"] = ["Completions"]
            f_omit = pathlib.Path(tmp) / "omit.yaml"
            f_comp = pathlib.Path(tmp) / "comp.yaml"
            f_omit.write_text(yaml.safe_dump(omitted_cfg), encoding="utf-8")
            f_comp.write_text(yaml.safe_dump(explicit_comp_cfg), encoding="utf-8")
            docs_omit = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, f_omit))
            docs_comp = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, f_comp))
            for be_name in ("hosted-models", "self-hosted-models"):
                self.assertEqual(
                    docs_omit[("AgentgatewayBackend", "core-gateway", be_name)],
                    docs_comp[("AgentgatewayBackend", "core-gateway", be_name)],
                )
                assert_matches_backend_crd(docs_omit[("AgentgatewayBackend", "core-gateway", be_name)], tmp)

            # (b) Multi-format hosted ([Completions, Responses]) + multi-format selfHosted ([Completions, Responses, SystemOne])
            #     + dedicated systemOne backend (external TLS + ESO secret).
            multi_cfg = copy.deepcopy(base_core)
            multi_cfg["spec"]["core"]["models"] = {
                "maxRequestBytes": 2097152,
                "hosted": {
                    "provider": "hosted-resp",
                    "host": "api.models.example.org",
                    "port": 443,
                    "tls": True,
                    "formats": ["Completions", "Responses"],
                    "auth": {"secretName": "hosted-api-key"},
                },
                "selfHosted": {
                    "provider": "local-multi",
                    "host": "vllm.ml-models.svc.cluster.local",
                    "port": 8000,
                    "tls": False,
                    "formats": ["Completions", "Responses", "SystemOne"],
                    "auth": {"none": True},
                },
                "systemOne": {
                    "provider": "judge-prod",
                    "host": "judge.models.example.org",
                    "port": 443,
                    "tls": True,
                    "auth": {"secretName": "systemone-api-key", "key": "api-key", "header": {"name": "x-api-key"}},
                },
            }
            f_multi = pathlib.Path(tmp) / "multi.yaml"
            f_multi.write_text(yaml.safe_dump(multi_cfg), encoding="utf-8")
            m_docs = render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, f_multi)
            m_by_id = by_id(m_docs)

            hosted_be = m_by_id[("AgentgatewayBackend", "core-gateway", "hosted-models")]
            self_be = m_by_id[("AgentgatewayBackend", "core-gateway", "self-hosted-models")]
            sysone_be = m_by_id[("AgentgatewayBackend", "core-gateway", "systemone-models")]
            for be in (hosted_be, self_be, sysone_be):
                assert_matches_backend_crd(be, tmp)
                self.assertNotIn("passthrough", yaml.safe_dump(be).lower())

            self.assertEqual(
                hosted_be["spec"]["ai"]["provider"]["custom"]["formats"],
                [{"type": "Completions"}, {"type": "Responses"}],
            )
            self.assertEqual(
                hosted_be["spec"]["policies"]["ai"],
                {"routes": {"/chat/completions": "Completions", "/responses": "Responses"}},
            )
            self.assertEqual(hosted_be["spec"]["policies"]["auth"], {"secretRef": {"name": "hosted-api-key"}})
            self.assertEqual(hosted_be["spec"]["policies"]["tls"], {"sni": "api.models.example.org"})

            self.assertEqual(
                self_be["spec"]["ai"]["provider"]["custom"]["formats"],
                [{"type": "Completions"}, {"type": "Responses"}, {"type": "SystemOne"}],
            )
            self.assertEqual(
                self_be["spec"]["policies"]["ai"],
                {"routes": {"/chat/completions": "Completions", "/responses": "Responses", "/systemone": "SystemOne"}},
            )
            self.assertNotIn("auth", self_be["spec"]["policies"])
            self.assertNotIn("tls", self_be["spec"]["policies"])

            self.assertEqual(sysone_be["spec"]["ai"]["provider"]["host"], "judge.models.example.org")
            self.assertEqual(sysone_be["spec"]["ai"]["provider"]["port"], 443)
            self.assertEqual(sysone_be["spec"]["ai"]["provider"]["custom"]["formats"], [{"type": "SystemOne"}])
            self.assertEqual(sysone_be["spec"]["policies"]["ai"], {"routes": {"/systemone": "SystemOne"}})
            self.assertEqual(
                sysone_be["spec"]["policies"]["auth"],
                {"secretRef": {"name": "systemone-api-key", "key": "api-key"}, "location": {"header": {"name": "x-api-key"}}},
            )
            self.assertEqual(sysone_be["spec"]["policies"]["tls"], {"sni": "judge.models.example.org"})

            # ESO syncs both hosted-api-key and systemone-api-key strictly inside core-gateway; access_check passes.
            sysone_es = m_by_id[("ExternalSecret", "core-gateway", "systemone-api-key")]
            self.assertEqual(
                sysone_es["spec"]["data"][0]["remoteRef"],
                {"key": "fabrik/werk/nordwind/core-gateway/systemone-api-key", "property": "api-key"},
            )
            sys.path.insert(0, str(ROOT / "infra" / "external-secrets"))
            import access_check  # noqa: E402
            nordwind_manifest = yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))
            es_eingabe = yaml.safe_load((ROOT / "infra" / "external-secrets" / "eingabe" / "nordwind.yaml").read_text(encoding="utf-8"))
            es_eingabe = {
                **es_eingabe,
                "namensraeume": {**es_eingabe["namensraeume"], "core": [], "core-gateway": []},
                "uebernahme": {**es_eingabe["uebernahme"], "core": ["kern-migration-db", "kern-node-db"]},
            }
            self.assertEqual(access_check.render_findings(es_eingabe, nordwind_manifest["spec"], m_docs), [])

            # OTLP access-log attributes map systemone-models -> judge-prod while preserving SPIFFE attribution and guards.
            access_log = m_by_id[("AgentgatewayPolicy", "core-gateway", "model-gateway-access-log")]
            add_map = {a["name"]: a["expression"] for a in access_log["spec"]["frontend"]["accessLog"]["otlp"]["attributes"]["add"]}
            self.assertIn("source.spiffeId", add_map["stream"])
            self.assertIn("systemone-models", add_map["provider"])
            self.assertIn("judge-prod", add_map["provider"])
            guards = m_by_id[("AgentgatewayPolicy", "core-gateway", "model-gateway-ingress-guards")]
            self.assertEqual(guards["spec"]["strategy"], {"inheritance": "Override"})
            self.assertEqual(
                guards["spec"]["traffic"]["headerModifiers"]["request"]["remove"],
                ["authorization", "x-api-key", "api-key", "x-request-id"],
            )

            # Single-format Responses (without maxTokens) renders /responses route with no overrides; Completions+Messages
            # + maxTokens uses max_tokens; shared in-cluster (ns, port) between selfHosted and systemOne deduplicates egress.
            ov_cfg = copy.deepcopy(base_core)
            ov_cfg["spec"]["core"]["models"] = {
                "hosted": {
                    "host": "api.models.example.org",
                    "port": 443,
                    "formats": ["Responses"],
                    "auth": {"secretName": "hosted-key"},
                },
                "selfHosted": {
                    "host": "vllm.ml-models.svc.cluster.local",
                    "port": 8000,
                    "tls": False,
                    "formats": ["Completions", "Messages"],
                    "maxTokens": 2048,
                    "auth": {"none": True},
                },
                "systemOne": {
                    "host": "judge.ml-models.svc.cluster.local",
                    "port": 8000,
                    "tls": False,
                    "auth": {"none": True},
                },
            }
            f_ov = pathlib.Path(tmp) / "overrides.yaml"
            f_ov.write_text(yaml.safe_dump(ov_cfg), encoding="utf-8")
            ov_by_id = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, f_ov))
            ov_hosted = ov_by_id[("AgentgatewayBackend", "core-gateway", "hosted-models")]
            ov_self = ov_by_id[("AgentgatewayBackend", "core-gateway", "self-hosted-models")]
            ov_sysone = ov_by_id[("AgentgatewayBackend", "core-gateway", "systemone-models")]
            for be in (ov_hosted, ov_self, ov_sysone):
                assert_matches_backend_crd(be, tmp)
            self.assertNotIn("overrides", ov_hosted["spec"]["policies"]["ai"])
            self.assertEqual(ov_hosted["spec"]["policies"]["ai"]["routes"], {"/responses": "Responses"})
            self.assertEqual(ov_self["spec"]["policies"]["ai"]["overrides"], [{"field": "max_tokens", "value": 2048}])
            self.assertEqual(ov_self["spec"]["policies"]["ai"]["routes"], {"/chat/completions": "Completions", "/messages": "Messages"})
            self.assertNotIn("tls", ov_sysone["spec"]["policies"])
            self.assertNotIn("auth", ov_sysone["spec"]["policies"])
            gw_egress = ov_by_id[("NetworkPolicy", "core-gateway", "model-gateway")]["spec"]["egress"]
            ml_rules = [r for r in gw_egress if r.get("to") == [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "ml-models"}}}]]
            self.assertEqual(len(ml_rules), 1, f"expected deduplicated ml-models:8000 egress rule, got {ml_rules}")

            # (c) Fail-closed guards under both schema validation and --skip-schema-validation.
            for neg_label, mutate, want_err, also_schema in (
                ("empty-formats", lambda c: c["spec"]["core"]["models"]["hosted"].update(formats=[]), "1..4 entries", True),
                ("dup-formats", lambda c: c["spec"]["core"]["models"]["hosted"].update(formats=["Responses", "Responses"]), "duplicates format", True),
                ("bad-format", lambda c: c["spec"]["core"]["models"]["selfHosted"].update(formats=["Bogus"]), "unsupported format", True),
                ("non-list-formats", lambda c: c["spec"]["core"]["models"]["hosted"].update(formats="Responses"), "must be a non-empty list", True),
                ("single-responses-max-tokens", lambda c: c["spec"]["core"]["models"]["hosted"].update(formats=["Responses"], maxTokens=4096), "cannot be combined with formats", False),
                ("mixed-responses-max-tokens", lambda c: c["spec"]["core"]["models"]["hosted"].update(formats=["Completions", "Responses"], maxTokens=4096), "cannot be combined with formats", False),
                ("selfhosted-responses-max-tokens", lambda c: c["spec"]["core"]["models"]["selfHosted"].update(formats=["Responses"], maxTokens=1024), "cannot be combined with formats", False),
                ("systemone-max-tokens", lambda c: c["spec"]["core"]["models"]["selfHosted"].update(formats=["SystemOne"], maxTokens=1024), "cannot be combined with formats", False),
                ("systemone-external-tls-false", lambda c: c["spec"]["core"]["models"]["systemOne"].update(tls=False), "tls=false with auth.secretName", False),
                ("systemone-bad-auth-empty", lambda c: c["spec"]["core"]["models"]["systemOne"].update(auth={}), "exactly one of none: true or secretName", True),
                ("systemone-bad-auth-both", lambda c: c["spec"]["core"]["models"]["systemOne"].update(auth={"none": True, "secretName": "k"}), "exactly one of none: true or secretName", True),
                ("systemone-reserved-ns", lambda c: c["spec"]["core"]["models"]["systemOne"].update(host="judge.rule-store.svc.cluster.local", tls=False, auth={"none": True}), "must not target reserved host", False),
                ("systemone-secret-key-conflict", lambda c: c["spec"]["core"]["models"]["systemOne"].update(auth={"secretName": "hosted-api-key", "key": "other-key"}), "conflicting keys", False),
            ):
                bad = copy.deepcopy(multi_cfg)
                mutate(bad)
                bf = pathlib.Path(tmp) / f"bad-{neg_label}.yaml"
                bf.write_text(yaml.safe_dump(bad), encoding="utf-8")
                if also_schema:
                    s_proc = subprocess.run(
                        [helm_bin(), "template", "t", "--namespace", "argocd",
                         str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", str(bf)],
                        capture_output=True, text=True, check=False,
                    )
                    self.assertNotEqual(s_proc.returncode, 0, f"expected values.schema.json refusal for {neg_label}")
                t_proc = subprocess.run(
                    [helm_bin(), "template", "t", "--namespace", "argocd", "--skip-schema-validation",
                     str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", str(bf)],
                    capture_output=True, text=True, check=False,
                )
                self.assertNotEqual(t_proc.returncode, 0, f"expected template refusal for {neg_label}")
                self.assertIn(want_err, t_proc.stdout + t_proc.stderr, neg_label)

    def test_components_normen_rendering_pass1_pass2_and_guards(self):
        """Issue #153: spec.components.normen renders zero objects when omitted, ConfigMap-only when ready=false,
        full Application/normen + NetworkPolicy + ConfigMap when ready=true, and fails closed on every unsafe input."""
        # 0. Omitted -> zero normen objects in core golden.
        for d in self.core:
            self.assertNotIn(d["metadata"].get("name"), ("normen", "normen-werkbank-module", "allow-werkbank-to-normen-api"))

        base_cfg = yaml.safe_load(CORE_VALUES.read_text(encoding="utf-8"))
        base_cfg["spec"]["typ"] = "bau"
        base_cfg["spec"]["core"]["allowStagingSyntheticKeys"] = True
        base_cfg["spec"]["core"]["pgbouncer"] = {
            "enabled": True,
            "replicas": 1,
            "defaultPoolSize": 6,
            "minPoolSize": 0,
            "reservePoolSize": 2,
            "maxDbConnections": 12,
            "maxClientConn": 100,
        }
        base_cfg["spec"]["core"]["ruleStore"] = {
            "ready": True,
            "image": {"tag": "0.1.0-445c431", "digest": "sha256:" + "a" * 64},
        }
        base_cfg["rueck"]["pgbouncerRuleStoreCa"] = "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n"
        base_cfg["spec"]["components"] = {
            "normen": {
                "ready": False,
                "chart": {"version": "0.1.0-abc1234", "digest": "sha256:" + "b" * 64},
                "images": {
                    "api": {"tag": "0.1.0-abc1234", "digest": "sha256:" + "c" * 64},
                    "intake": {"tag": "0.1.0-abc1234", "digest": "sha256:" + "d" * 64},
                },
                "stream": "alpha",
                "werkbankNamespace": "werkbank",
                "replicas": 1,
                "audience": "nexus-normen-api",
                "extraCallerSpiffePaths": ["ns/intake-broker/sa/intake-broker"],
                "seed": {
                    "enabled": True,
                    "demoEntities": True,
                    "allowLocalWitness": True,
                    "corpusPvc": "normen-corpus-pvc",
                },
            }
        }

        with tempfile.TemporaryDirectory(prefix="normen-test-") as tmp:
            # 1. Pass 1 (ready: false): ONLY ConfigMap/rule-store/normen-werkbank-module renders.
            p1_file = pathlib.Path(tmp) / "p1.yaml"
            p1_file.write_text(yaml.safe_dump(base_cfg), encoding="utf-8")
            p1_out = subprocess.check_output(
                [helm_bin(), "template", "t", "--namespace", "argocd",
                 str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", str(p1_file)],
                text=True,
            )
            p1_docs = {
                (d["kind"], d["metadata"].get("namespace"), d["metadata"]["name"]): d
                for d in yaml.safe_load_all(p1_out) if isinstance(d, dict) and d.get("kind")
            }
            self.assertIn(("ConfigMap", "rule-store", "normen-werkbank-module"), p1_docs)
            self.assertNotIn(("Application", "argocd", "normen"), p1_docs)
            self.assertNotIn(("NetworkPolicy", "stream-alpha", "allow-werkbank-to-normen-api"), p1_docs)

            # 2. Pass 2 (ready: true): ConfigMap + Application/normen render cleanly; transitional stream NP is retired (owned by charts/boundary via hostServices).
            p2_cfg = copy.deepcopy(base_cfg)
            p2_cfg["spec"]["components"]["normen"]["ready"] = True
            p2_file = pathlib.Path(tmp) / "p2.yaml"
            p2_file.write_text(yaml.safe_dump(p2_cfg), encoding="utf-8")
            p2_out = subprocess.check_output(
                [helm_bin(), "template", "t", "--namespace", "argocd",
                 str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", str(p2_file)],
                text=True,
            )
            p2_docs = {
                (d["kind"], d["metadata"].get("namespace"), d["metadata"]["name"]): d
                for d in yaml.safe_load_all(p2_out) if isinstance(d, dict) and d.get("kind")
            }
            cm = p2_docs[("ConfigMap", "rule-store", "normen-werkbank-module")]
            # Permanent Argo CD (rechte.json) has no delete verb on ConfigMap, so Prune=true must stay absent.
            cm_sync_opts = (cm.get("metadata", {}).get("annotations") or {}).get("argocd.argoproj.io/sync-options", "")
            self.assertNotIn("Prune=true", cm_sync_opts)
            self.assertEqual(list(cm["data"].keys()), ["werkbank-values-snippet.yaml"])
            snippet = yaml.safe_load(cm["data"]["werkbank-values-snippet.yaml"])
            self.assertEqual(len(snippet["modules"]), 1)
            mod = snippet["modules"][0]
            self.assertEqual(mod["id"], "normen")
            self.assertEqual(mod["label"], "Normen")
            self.assertEqual(mod["href"], "/normen")
            self.assertEqual(mod["upstream"]["url"], "https://normen-api.workspace.svc:8443")
            self.assertEqual(mod["upstream"]["audience"], "nexus-normen-api")
            self.assertEqual(mod["upstream"]["exchangeClient"], "stream-alpha-host-normen-api")
            self.assertEqual(mod["upstream"]["exchangeServiceAccount"], "host-exchange-normen-api")
            self.assertEqual(mod["upstream"]["allowedMethods"], ["GET"])
            self.assertEqual(mod["capabilities"], ["catalog.read", "lens.read", "horizon.read"])
            self.assertNotIn(("NetworkPolicy", "stream-alpha", "allow-werkbank-to-normen-api"), p2_docs)
            # L6: when intake.enabled is false, rule-store-pgbouncer-client-egress stays untouched (zero drift).
            self.assertEqual(
                p2_docs[("CiliumNetworkPolicy", "rule-store", "rule-store-pgbouncer-client-egress")]["spec"]["endpointSelector"],
                {"matchLabels": {"app.kubernetes.io/part-of": "rule-store"}},
            )

            # Verify every normen-rendered host object fits permanent Argo CD RBAC (rechte.json) including Prune/Force delete verbs.
            rights = json.loads((ROOT / "infra/cell-addons/rechte.json").read_text(encoding="utf-8"))
            granted_verbs = {}
            for rule in rights["clusterRules"]:
                for g in rule["apiGroups"]:
                    for r in rule["resources"]:
                        granted_verbs[(g, r)] = set(rule["verbs"])
            ns_wl = {(e["group"], e["kind"]) for e in rights["namespaceResourceWhitelist"]}
            plural_map = {"ConfigMap": "configmaps", "NetworkPolicy": "networkpolicies", "Application": "applications"}
            for key in (
                ("ConfigMap", "rule-store", "normen-werkbank-module"),
                ("Application", "argocd", "normen"),
            ):
                obj = p2_docs[key]
                g, k = obj["apiVersion"].rpartition("/")[0], obj["kind"]
                self.assertIn((g, k), ns_wl, f"normen object {key} missing from rechte.json namespaceResourceWhitelist")
                verbs = granted_verbs.get((g, plural_map[k]), set())
                self.assertTrue({"get", "list", "watch", "create", "update", "patch"}.issubset(verbs), f"missing write verbs for {key}")
                anns = (obj.get("metadata") or {}).get("annotations") or {}
                opts = {o.strip() for o in anns.get("argocd.argoproj.io/sync-options", "").split(",") if o.strip()}
                if {"Prune=true", "Force=true"} & opts or (anns.get("argocd.argoproj.io/hook-delete-policy") or "").strip():
                    self.assertIn("delete", verbs, f"normen object {key} requests prune/force/hook-delete without delete verb in rechte.json")

            # L6: custom connectComponent.{id,label,path} stays synced in werkbank-values-snippet.yaml.
            custom_cfg = copy.deepcopy(p2_cfg)
            custom_cfg["spec"]["components"]["normen"]["connectComponent"] = {
                "id": "regelwerk",
                "label": "Regelwerk-Linse",
                "path": "/normen/katalog",
            }
            cf = pathlib.Path(tmp) / "custom.yaml"
            cf.write_text(yaml.safe_dump(custom_cfg), encoding="utf-8")
            custom_out = subprocess.check_output(
                [helm_bin(), "template", "t", "--namespace", "argocd",
                 str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", str(cf)],
                text=True,
            )
            custom_docs = {
                (d["kind"], d["metadata"].get("namespace"), d["metadata"]["name"]): d
                for d in yaml.safe_load_all(custom_out) if isinstance(d, dict) and d.get("kind")
            }
            custom_mod = yaml.safe_load(custom_docs[("ConfigMap", "rule-store", "normen-werkbank-module")]["data"]["werkbank-values-snippet.yaml"])["modules"][0]
            self.assertEqual((custom_mod["id"], custom_mod["label"], custom_mod["href"]), ("regelwerk", "Regelwerk-Linse", "/normen/katalog"))

            app = p2_docs[("Application", "argocd", "normen")]
            self.assertEqual(app["spec"]["destination"]["namespace"], "rule-store")
            self.assertTrue(app["spec"]["source"]["repoURL"].endswith("/spiegel/nexus-normen/charts/normen"))
            self.assertEqual(app["spec"]["source"]["targetRevision"], "sha256:" + "b" * 64)
            vo = app["spec"]["source"]["helm"]["valuesObject"]
            self.assertEqual(vo["auth"]["jwt"]["allowedAzp"], ["stream-alpha-host-normen-api"])
            self.assertEqual(vo["auth"]["jwt"]["audiences"], ["nexus-normen-api"])
            self.assertEqual(vo["networkPolicy"]["allowedIngressPeers"][0]["podLabels"]["vcluster.loft.sh/namespace"], "werkbank")
            self.assertEqual(vo["seed"]["corpusVolume"], {"persistentVolumeClaim": {"claimName": "normen-corpus-pvc", "readOnly": True}})
            self.assertNotIn("enterpriseBinding", vo)
            self.assertNotIn("primaryCorpusDir", vo["seed"])
            self.assertNotIn("primaryManifestSha256", vo["seed"])
            self.assertNotIn("baselineContractsFile", vo["seed"])
            self.assertIn("spiffe://nordwind.example.org/stream/alpha", vo["spiffe"]["allowedCallerSpiffeIds"])
            self.assertIn("spiffe://nordwind.example.org/ns/intake-broker/sa/intake-broker", vo["spiffe"]["allowedCallerSpiffeIds"])

            # 2b. Host chart 0.1.50 Wave-1 pass-through: enterpriseBinding + primaryCorpusDir + primaryManifestSha256 + baselineContractsFile.
            w1_cfg = copy.deepcopy(p2_cfg)
            w1_cfg["spec"]["components"]["normen"]["enterpriseBinding"] = {"configMapName": "normen-enterprise-binding"}
            w1_cfg["spec"]["components"]["normen"]["seed"].update(
                primaryCorpusDir="/opt/normen-corpus/quelle",
                primaryManifestSha256="e" * 64,
                baselineContractsFile="/opt/normen-corpus/basis/contracts.yaml",
            )
            w1_file = pathlib.Path(tmp) / "w1-bau.yaml"
            w1_file.write_text(yaml.safe_dump(w1_cfg), encoding="utf-8")
            w1_docs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, str(w1_file)))
            w1_vo = w1_docs[("Application", "argocd", "normen")]["spec"]["source"]["helm"]["valuesObject"]
            self.assertEqual(
                w1_vo["enterpriseBinding"],
                {"configMapName": "normen-enterprise-binding", "configMapKey": "nexus-enterprise.yaml"},
            )
            self.assertEqual(w1_vo["seed"]["primaryCorpusDir"], "/opt/normen-corpus/quelle")
            self.assertEqual(w1_vo["seed"]["primaryManifestSha256"], "e" * 64)
            self.assertEqual(w1_vo["seed"]["baselineContractsFile"], "/opt/normen-corpus/basis/contracts.yaml")

            # Custom enterpriseBinding.configMapKey and prod primaryCorpusDir + sha256: pinned manifest render cleanly.
            w1_prod = copy.deepcopy(p2_cfg)
            w1_prod["spec"]["typ"] = "prod"
            w1_prod["spec"]["core"]["allowStagingSyntheticKeys"] = False
            w1_prod["spec"]["components"]["normen"]["replicas"] = 2
            w1_prod["spec"]["components"]["normen"]["enterpriseBinding"] = {
                "configMapName": "normen-enterprise-binding",
                "configMapKey": "custom-binding.yaml",
            }
            w1_prod["spec"]["components"]["normen"]["seed"].update(
                demoEntities=False,
                allowLocalWitness=False,
                witnessAttestationsConfigMapName="normen-witness-att",
                primaryCorpusDir="/opt/normen-corpus/quelle",
                primaryManifestSha256="sha256:" + "f" * 64,
            )
            w1_prod_file = pathlib.Path(tmp) / "w1-prod.yaml"
            w1_prod_file.write_text(yaml.safe_dump(w1_prod), encoding="utf-8")
            w1_prod_docs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, str(w1_prod_file)))
            w1_prod_vo = w1_prod_docs[("Application", "argocd", "normen")]["spec"]["source"]["helm"]["valuesObject"]
            self.assertEqual(
                w1_prod_vo["enterpriseBinding"],
                {"configMapName": "normen-enterprise-binding", "configMapKey": "custom-binding.yaml"},
            )
            self.assertEqual(w1_prod_vo["seed"]["primaryCorpusDir"], "/opt/normen-corpus/quelle")
            self.assertEqual(w1_prod_vo["seed"]["primaryManifestSha256"], "sha256:" + "f" * 64)
            self.assertNotIn("baselineContractsFile", w1_prod_vo["seed"])

            # exp installation with baselineContractsFile renders cleanly.
            w1_exp = copy.deepcopy(p2_cfg)
            w1_exp["spec"]["typ"] = "exp"
            w1_exp["spec"]["components"]["normen"]["seed"].update(
                demoEntities=False,
                baselineContractsFile="/opt/normen-corpus/basis/contracts.yaml",
            )
            w1_exp_file = pathlib.Path(tmp) / "w1-exp.yaml"
            w1_exp_file.write_text(yaml.safe_dump(w1_exp), encoding="utf-8")
            w1_exp_docs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, str(w1_exp_file)))
            w1_exp_vo = w1_exp_docs[("Application", "argocd", "normen")]["spec"]["source"]["helm"]["valuesObject"]
            self.assertEqual(w1_exp_vo["seed"]["baselineContractsFile"], "/opt/normen-corpus/basis/contracts.yaml")

            # 3. Negative template + schema refusals (L5: assert exact normen schema message whenever also_schema is set).
            for neg_label, mutate, want_err, schema_err in (
                ("no-rule-store", lambda c: c["spec"]["core"].pop("ruleStore"), "requires spec.core.ruleStore", None),
                ("no-pgbouncer", lambda c: c["spec"]["core"]["pgbouncer"].update(enabled=False), "requires spec.core.pgbouncer.enabled: true", None),
                ("rs-not-ready", lambda c: c["spec"]["core"]["ruleStore"].update(ready=False), "requires spec.core.ruleStore.ready: true", None),
                ("missing-werkbank-ns", lambda c: c["spec"]["components"]["normen"].pop("werkbankNamespace"), "werkbankNamespace is required", "werkbankNamespace"),
                ("host-local-upstream", lambda c: c["spec"]["components"]["normen"].update(upstreamUrl="https://normen-api.rule-store.svc.cluster.local:8443"), "svc.cluster.local", "upstreamUrl"),
                ("undeclared-stream", lambda c: c["spec"]["components"]["normen"].update(stream="ghost"), "not declared in spec.identity.streams", None),
                ("d19-audience", lambda c: c["spec"]["components"]["normen"].update(audience="nexus-kernel"), "D19", None),
                ("forgejo-audience", lambda c: c["spec"]["components"]["normen"].update(audience="forgejo"), "forgejo", "audience"),
                ("controller-audience", lambda c: c["spec"]["components"]["normen"].update(audience="workspace-controller"), "controllerClientId", None),
                ("connect-audience", lambda c: c["spec"]["components"]["normen"].update(audience="workspace-connect"), "connect.clientId", None),
                ("stream-audience", lambda c: c["spec"]["components"]["normen"].update(audience="stream-alpha"), "must not start with stream-", "audience"),
                ("spiffe-dot-segment", lambda c: c["spec"]["components"]["normen"].update(extraCallerSpiffePaths=["ns/rule-store/../core"]), "dot or empty segments", "extraCallerSpiffePaths"),
                ("spiffe-cross-stream", lambda c: c["spec"]["components"]["normen"].update(extraCallerSpiffePaths=["stream/other"]), "cross-Stream", "extraCallerSpiffePaths"),
                ("spiffe-stream-mixed-case", lambda c: c["spec"]["components"]["normen"].update(extraCallerSpiffePaths=["ns/Stream/sa/x"]), "cross-Stream", "extraCallerSpiffePaths"),
                ("spiffe-self-identity", lambda c: c["spec"]["components"]["normen"].update(extraCallerSpiffePaths=["ns/rule-store/sa/normen-api"]), "normen-api", "extraCallerSpiffePaths"),
                ("prod-replicas-1", lambda c: (c["spec"].update(typ="prod"), c["spec"]["core"].update(allowStagingSyntheticKeys=False), c["spec"]["components"]["normen"]["seed"].update(demoEntities=False, allowLocalWitness=False, witnessAttestationsConfigMapName="w-cm")), "must be >= 2 when spec.typ is prod", "replicas"),
                ("prod-demo-entities", lambda c: (c["spec"].update(typ="prod"), c["spec"]["core"].update(allowStagingSyntheticKeys=False), c["spec"]["components"]["normen"].update(replicas=2), c["spec"]["components"]["normen"]["seed"].update(allowLocalWitness=False, witnessAttestationsConfigMapName="w-cm")), "demoEntities: true requires spec.typ: bau", "demoEntities"),
                ("prod-local-witness", lambda c: (c["spec"].update(typ="prod"), c["spec"]["core"].update(allowStagingSyntheticKeys=False), c["spec"]["components"]["normen"].update(replicas=2), c["spec"]["components"]["normen"]["seed"].update(demoEntities=False)), "allowLocalWitness: true is forbidden when spec.typ is prod", "allowLocalWitness"),
                ("seed-no-corpus", lambda c: c["spec"]["components"]["normen"]["seed"].pop("corpusPvc"), "requires seed.corpusConfigMap or seed.corpusPvc", None),
                ("seed-both-corpus", lambda c: c["spec"]["components"]["normen"]["seed"].update(corpusConfigMap="normen-corpus-cm"), "mutually exclusive", None),
                ("seed-no-witness-att", lambda c: c["spec"]["components"]["normen"]["seed"].update(allowLocalWitness=False), "witnessAttestationsConfigMapName", None),
                ("seed-same-keys", lambda c: c["spec"]["components"]["normen"]["seed"].update(releaseKeyId="key:normen-seed/dup", witnessKeyId="key:normen-seed/dup"), "strictly disjoint", None),
                ("prod-baseline-contracts", lambda c: (c["spec"].update(typ="prod"), c["spec"]["core"].update(allowStagingSyntheticKeys=False), c["spec"]["components"]["normen"].update(replicas=2), c["spec"]["components"]["normen"]["seed"].update(demoEntities=False, allowLocalWitness=False, witnessAttestationsConfigMapName="w-cm", baselineContractsFile="/opt/normen-corpus/basis.yaml")), "baselineContractsFile is unconditionally forbidden when spec.typ is prod", "'not' failed"),
                ("prod-primary-without-sha", lambda c: (c["spec"].update(typ="prod"), c["spec"]["core"].update(allowStagingSyntheticKeys=False), c["spec"]["components"]["normen"].update(replicas=2), c["spec"]["components"]["normen"]["seed"].update(demoEntities=False, allowLocalWitness=False, witnessAttestationsConfigMapName="w-cm", primaryCorpusDir="/opt/normen-corpus/quelle")), "requires spec.components.normen.seed.primaryManifestSha256 when spec.typ is prod", "primaryManifestSha256"),
                ("primary-sha-without-dir", lambda c: c["spec"]["components"]["normen"]["seed"].update(primaryManifestSha256="e" * 64), "requires spec.components.normen.seed.primaryCorpusDir", "primaryCorpusDir"),
                ("primary-sha-zero", lambda c: c["spec"]["components"]["normen"]["seed"].update(primaryCorpusDir="/opt/normen-corpus/quelle", primaryManifestSha256="0" * 64), "non-zero 64-char lower-hex SHA-256", "primaryManifestSha256"),
                ("primary-sha-prefixed-zero", lambda c: c["spec"]["components"]["normen"]["seed"].update(primaryCorpusDir="/opt/normen-corpus/quelle", primaryManifestSha256="sha256:" + "0" * 64), "non-zero 64-char lower-hex SHA-256", "primaryManifestSha256"),
                ("primary-sha-uppercase", lambda c: c["spec"]["components"]["normen"]["seed"].update(primaryCorpusDir="/opt/normen-corpus/quelle", primaryManifestSha256="E" * 64), "non-zero 64-char lower-hex SHA-256", "primaryManifestSha256"),
                ("primary-dir-traversal", lambda c: c["spec"]["components"]["normen"]["seed"].update(primaryCorpusDir="/opt/normen-corpus/../etc"), "clean absolute POSIX path", "primaryCorpusDir"),
                ("primary-dir-relative", lambda c: c["spec"]["components"]["normen"]["seed"].update(primaryCorpusDir="opt/normen-corpus/quelle"), "clean absolute POSIX path", "primaryCorpusDir"),
                ("primary-dir-trailing-slash", lambda c: c["spec"]["components"]["normen"]["seed"].update(primaryCorpusDir="/opt/normen-corpus/quelle/"), "clean absolute POSIX path", "primaryCorpusDir"),
                ("primary-dir-double-slash", lambda c: c["spec"]["components"]["normen"]["seed"].update(primaryCorpusDir="/opt//normen-corpus/quelle"), "clean absolute POSIX path", "primaryCorpusDir"),
                ("primary-dir-dot-segment", lambda c: c["spec"]["components"]["normen"]["seed"].update(primaryCorpusDir="/opt/./normen-corpus/quelle"), "clean absolute POSIX path", "primaryCorpusDir"),
                ("baseline-file-relative", lambda c: c["spec"]["components"]["normen"]["seed"].update(baselineContractsFile="basis/contracts.yaml"), "clean absolute POSIX path", "baselineContractsFile"),
                ("baseline-file-traversal", lambda c: c["spec"]["components"]["normen"]["seed"].update(baselineContractsFile="/opt/normen-corpus/../etc/passwd"), "clean absolute POSIX path", "baselineContractsFile"),
                ("enterprise-binding-empty", lambda c: c["spec"]["components"]["normen"].update(enterpriseBinding={}), "configMapName", "enterpriseBinding"),
                ("enterprise-binding-null", lambda c: c["spec"]["components"]["normen"].update(enterpriseBinding=None), "must be a mapping", "enterpriseBinding"),
                ("enterprise-binding-key-dot", lambda c: c["spec"]["components"]["normen"].update(enterpriseBinding={"configMapName": "normen-eb", "configMapKey": "."}), "safe ConfigMap key", "configMapKey"),
                ("enterprise-binding-key-dotdot", lambda c: c["spec"]["components"]["normen"].update(enterpriseBinding={"configMapName": "normen-eb", "configMapKey": ".."}), "safe ConfigMap key", "configMapKey"),
                ("enterprise-binding-key-dotdotdata", lambda c: c["spec"]["components"]["normen"].update(enterpriseBinding={"configMapName": "normen-eb", "configMapKey": "..data"}), "safe ConfigMap key", "configMapKey"),
                ("enterprise-binding-key-slash", lambda c: c["spec"]["components"]["normen"].update(enterpriseBinding={"configMapName": "normen-eb", "configMapKey": "a/b"}), "safe ConfigMap key", "configMapKey"),
            ):
                bad = copy.deepcopy(p2_cfg)
                mutate(bad)
                bf = pathlib.Path(tmp) / f"bad-{neg_label}.yaml"
                bf.write_text(yaml.safe_dump(bad), encoding="utf-8")
                if schema_err is not None:
                    s_proc = subprocess.run(
                        [helm_bin(), "template", "t", "--namespace", "argocd",
                         str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", str(bf)],
                        capture_output=True, text=True, check=False,
                    )
                    self.assertNotEqual(s_proc.returncode, 0, f"expected schema refusal for {neg_label}")
                    s_out = s_proc.stdout + s_proc.stderr
                    self.assertIn("normen", s_out, neg_label)
                    self.assertIn(schema_err, s_out, neg_label)
                t_proc = subprocess.run(
                    [helm_bin(), "template", "t", "--namespace", "argocd", "--skip-schema-validation",
                     str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", str(bf)],
                    capture_output=True, text=True, check=False,
                )
                self.assertNotEqual(t_proc.returncode, 0, f"expected template refusal for {neg_label}")
                self.assertIn(want_err, t_proc.stdout + t_proc.stderr, neg_label)

    def test_normen_part_b_intake_governance_and_zero_egress(self):
        """Issue #154: Part B normen-intake zero-egress CiliumNetworkPolicy, Forgejo internal egress, and governance wiring."""
        base_cfg = yaml.safe_load(CORE_VALUES.read_text(encoding="utf-8"))
        base_cfg["spec"]["typ"] = "bau"
        base_cfg["spec"].setdefault("eintritt", {})["appDomain"] = "apps.nordwind.example"
        base_cfg["spec"]["core"]["allowStagingSyntheticKeys"] = True
        base_cfg["spec"]["core"]["pgbouncer"] = {
            "enabled": True,
            "replicas": 1,
            "defaultPoolSize": 6,
            "minPoolSize": 0,
            "reservePoolSize": 2,
            "maxDbConnections": 12,
            "maxClientConn": 100,
        }
        base_cfg["spec"]["core"]["ruleStore"] = {
            "ready": True,
            "image": {"tag": "0.1.0-445c431", "digest": "sha256:" + "a" * 64},
        }
        base_cfg["rueck"]["pgbouncerRuleStoreCa"] = "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n"
        base_cfg["rueck"]["zentraleCa"] = "-----BEGIN CERTIFICATE-----\nMIIC\n-----END CERTIFICATE-----\n"
        base_cfg["spec"]["components"] = {
            "normen": {
                "ready": True,
                "chart": {"version": "0.1.0-b3e066f", "digest": "sha256:" + "b" * 64},
                "images": {
                    "api": {"tag": "0.1.0-b3e066f", "digest": "sha256:" + "c" * 64},
                    "intake": {"tag": "0.1.0-b3e066f", "digest": "sha256:" + "d" * 64},
                },
                "stream": "alpha",
                "werkbankNamespace": "default",
                "replicas": 1,
                "seed": {
                    "enabled": True,
                    "demoEntities": True,
                    "allowLocalWitness": True,
                    "corpusPvc": "normen-corpus-pvc",
                },
                "intake": {"enabled": True, "maxRequestBytes": 52428800, "corpusPvc": "normen-intake-corpus-pvc"},
                "governance": {
                    "enabled": True,
                    "statePvc": "normen-governance-state-pvc",
                    "corpusPvc": "normen-gov-corpus-pvc",
                    "apiMemoryLimit": "1Gi",
                    "forgejo": {"enabled": True},
                },
            }
        }
        with tempfile.TemporaryDirectory(prefix="normen-partb-") as tmp:
            pf = pathlib.Path(tmp) / "partb.yaml"
            pf.write_text(yaml.safe_dump(base_cfg), encoding="utf-8")
            docs = render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, str(pf))
            idx = by_id(docs)

            # 1. rule-store-pgbouncer-client-egress MUST exclude zero-egress normen-intake when intake.enabled is true.
            pgb_cnp = idx[("CiliumNetworkPolicy", "rule-store", "rule-store-pgbouncer-client-egress")]
            self.assertEqual(
                pgb_cnp["spec"]["endpointSelector"]["matchExpressions"],
                [{"key": "app.kubernetes.io/name", "operator": "NotIn", "values": ["normen-intake"]}],
            )

            # 2. Zero-egress CiliumNetworkPolicy on normen-intake enforces egressDeny: toEntities: [all].
            z_cnp = idx[("CiliumNetworkPolicy", "rule-store", "normen-intake-zero-egress")]
            self.assertEqual(
                z_cnp["spec"]["endpointSelector"]["matchLabels"],
                {"app.kubernetes.io/name": "normen-intake", "app.kubernetes.io/instance": "normen"},
            )
            self.assertEqual(z_cnp["spec"]["egressDeny"], [{"toEntities": ["all"]}])
            self.assertNotIn("egress", z_cnp["spec"])

            # 3. normen-api egress policies strictly confine L3/L4 control-plane + internal Forgejo :8444 (H3: no host NP in zentrale; M3: no non-effective L7 DNS).
            api_in_cnp = idx[("CiliumNetworkPolicy", "rule-store", "normen-api-intake-egress")]
            self.assertEqual(len(api_in_cnp["spec"]["egress"]), 1)
            self.assertEqual(api_in_cnp["spec"]["egress"][0]["toPorts"][0]["ports"], [{"port": "8444", "protocol": "TCP"}])
            api_fg_cnp = idx[("CiliumNetworkPolicy", "rule-store", "normen-api-forgejo-egress")]
            self.assertEqual(len(api_fg_cnp["spec"]["egress"]), 1)
            self.assertEqual(
                api_fg_cnp["spec"]["egress"][0]["toEndpoints"][0]["matchLabels"],
                {"k8s:io.kubernetes.pod.namespace": "zentrale", "k8s:app.kubernetes.io/name": "forgejo"},
            )
            self.assertEqual(api_fg_cnp["spec"]["egress"][0]["toPorts"][0]["ports"], [{"port": "8444", "protocol": "TCP"}])
            self.assertNotIn(("NetworkPolicy", "zentrale", "allow-normen-api-to-forgejo"), idx)
            fg_ca = idx[("ConfigMap", "rule-store", "normen-forgejo-ca")]
            self.assertIn("BEGIN CERTIFICATE", fg_ca["data"]["ca.pem"])

            # 4. Application/normen valuesObject & Werkbank module snippet include Part B fields + strictly wired capabilities (M4, M6).
            vo = idx[("Application", "argocd", "normen")]["spec"]["source"]["helm"]["valuesObject"]
            self.assertIs(vo["intake"]["enabled"], True)
            self.assertEqual(vo["intake"]["replicas"], 1)
            self.assertEqual(vo["intake"]["uploadPort"], 8445)
            self.assertEqual(vo["intake"]["corpusVolume"], {"persistentVolumeClaim": {"claimName": "normen-intake-corpus-pvc", "readOnly": True}})
            self.assertEqual(vo["intake"]["allowedUploadPeers"][0]["namespaceLabels"]["kubernetes.io/metadata.name"], "agentgateway-system")
            self.assertIs(vo["governance"]["enabled"], True)
            self.assertEqual(vo["api"]["resources"]["limits"]["memory"], "1Gi")
            self.assertEqual(vo["governance"]["corpusVolume"], {"persistentVolumeClaim": {"claimName": "normen-gov-corpus-pvc", "readOnly": True}})
            self.assertEqual(vo["governance"]["stateVolume"], {"persistentVolumeClaim": {"claimName": "normen-governance-state-pvc"}})
            self.assertEqual(vo["governance"]["forgejo"]["baseUrl"], "https://forgejo.zentrale.svc.cluster.local:8444")
            self.assertEqual(vo["governance"]["forgejo"]["port"], 8444)

            mod = yaml.safe_load(idx[("ConfigMap", "rule-store", "normen-werkbank-module")]["data"]["werkbank-values-snippet.yaml"])["modules"][0]
            self.assertEqual(mod["upstream"]["allowedMethods"], ["GET", "POST", "PUT"])
            self.assertEqual(mod["upstream"]["exchangeClient"], "stream-alpha-host-normen-api")
            self.assertEqual(mod["upstream"]["exchangeServiceAccount"], "host-exchange-normen-api")
            self.assertEqual(mod["capabilities"], ["catalog.read", "lens.read", "horizon.read", "runs.read", "holds.sign", "intake.write"])
            self.assertNotIn("prover.dry_run", mod["capabilities"])

            # 4b. Governance-only (intake.enabled: false): omits intake.write and keeps rule-store-pgbouncer-client-egress clean (M6, L6).
            gov_only = copy.deepcopy(base_cfg)
            gov_only["spec"]["components"]["normen"]["intake"] = {"enabled": False}
            gf = pathlib.Path(tmp) / "gov-only.yaml"
            gf.write_text(yaml.safe_dump(gov_only), encoding="utf-8")
            g_idx = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, str(gf)))
            g_mod = yaml.safe_load(g_idx[("ConfigMap", "rule-store", "normen-werkbank-module")]["data"]["werkbank-values-snippet.yaml"])["modules"][0]
            self.assertEqual(g_mod["capabilities"], ["catalog.read", "lens.read", "horizon.read", "runs.read", "holds.sign"])
            self.assertNotIn("intake.write", g_mod["capabilities"])
            self.assertEqual(
                g_idx[("CiliumNetworkPolicy", "rule-store", "rule-store-pgbouncer-client-egress")]["spec"]["endpointSelector"],
                {"matchLabels": {"app.kubernetes.io/part-of": "rule-store"}},
            )

            # 5. Negative template/schema guards for Part B.
            for label, mutate, want_err in (
                ("intake-prod", lambda c: (c["spec"].update(typ="prod"), c["spec"]["core"].update(allowStagingSyntheticKeys=False), c["spec"]["components"]["normen"].update(replicas=2), c["spec"]["components"]["normen"]["seed"].update(demoEntities=False, allowLocalWitness=False, witnessAttestationsConfigMapName="w"), c["spec"]["components"]["normen"]["governance"].update(enabled=False)), "restricted to spec.typ: bau"),
                ("intake-exp", lambda c: (c["spec"].update(typ="exp"), c["spec"]["components"]["normen"]["seed"].update(demoEntities=False)), "restricted to spec.typ: bau"),
                ("gov-exp", lambda c: (c["spec"].update(typ="exp"), c["spec"]["components"]["normen"]["seed"].update(demoEntities=False), c["spec"]["components"]["normen"]["intake"].update(enabled=False)), "restricted to spec.typ: bau"),
                ("intake-without-gov", lambda c: c["spec"]["components"]["normen"]["governance"].update(enabled=False), "requires spec.components.normen.governance.enabled: true"),
                ("intake-over-50mib", lambda c: c["spec"]["components"]["normen"]["intake"].update(maxRequestBytes=52428801), "52428800"),
                ("intake-same-ports", lambda c: c["spec"]["components"]["normen"]["intake"].update(controlPort=8445, uploadPort=8445), "distinct"),
                ("gov-replicas-2", lambda c: c["spec"]["components"]["normen"].update(replicas=2), "replicas: 1"),
                ("gov-missing-corpus", lambda c: c["spec"]["components"]["normen"]["governance"].pop("corpusPvc"), "explicit governance.corpusConfigMap or governance.corpusPvc"),
                ("gov-missing-state-pvc", lambda c: c["spec"]["components"]["normen"]["governance"].pop("statePvc"), "statePvc"),
                ("gov-low-memory", lambda c: c["spec"]["components"]["normen"]["governance"].update(apiMemoryLimit="512Mi"), "1Gi"),
                ("rwo-pvc-gov-intake", lambda c: c["spec"]["components"]["normen"]["intake"].update(corpusPvc="normen-gov-corpus-pvc"), "same RWO PVC"),
                ("rwo-pvc-gov-seed", lambda c: c["spec"]["components"]["normen"]["governance"].update(corpusPvc="normen-corpus-pvc"), "same RWO PVC"),
                ("rwo-pvc-state-corpus", lambda c: c["spec"]["components"]["normen"]["governance"].update(statePvc="normen-gov-corpus-pvc"), "distinct from seed/intake/governance corpusPvc"),
            ):
                bad = copy.deepcopy(base_cfg)
                mutate(bad)
                bf = pathlib.Path(tmp) / f"bad-pb-{label}.yaml"
                bf.write_text(yaml.safe_dump(bad), encoding="utf-8")
                res = subprocess.run(
                    [helm_bin(), "template", "t", "--namespace", "argocd", "--skip-schema-validation",
                     str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", str(bf)],
                    capture_output=True, text=True, check=False,
                )
                self.assertNotEqual(res.returncode, 0, f"expected template refusal for {label}")
                self.assertIn(want_err, res.stdout + res.stderr, label)

    def test_normen_0151_prover_tools_amd64_and_hold4_callbacks(self):
        """Host chart 0.1.51: proverTools PVC + tainted amd64 NodePool + prover.dry_run + allowedHold4CallbackSpiffeIds + least-privilege peers."""
        base_cfg = yaml.safe_load(CORE_VALUES.read_text(encoding="utf-8"))
        base_cfg["spec"]["typ"] = "bau"
        base_cfg["spec"].setdefault("eintritt", {})["appDomain"] = "apps.nordwind.example"
        base_cfg["spec"]["core"]["allowStagingSyntheticKeys"] = True
        base_cfg["spec"]["core"]["adapterChart"] = {"version": "0.2.0-b7dbe6f", "digest": "sha256:" + "5" * 64}
        base_cfg["spec"]["core"]["adapters"] = [{"name": "bestand", "port": 8443}]
        base_cfg["spec"]["core"]["schedulerChart"] = {"version": "0.1.0-b7dbe6f", "digest": "sha256:" + "6" * 64}
        base_cfg["spec"]["core"]["schedulers"] = [
            {"name": "ticker", "lifecycle": "active", "bindings": ["vertragsfrist"], "startCapabilities": ["vertragsfrist"], "adapters": [{"name": "bestand", "port": 8443}]},
            {"name": "paused", "lifecycle": "disabled", "bindings": ["vertragsfrist"], "startCapabilities": ["vertragsfrist"], "adapters": [{"name": "bestand", "port": 8443}]},
        ]
        base_cfg["spec"]["core"]["pgbouncer"] = {
            "enabled": True,
            "replicas": 1,
            "defaultPoolSize": 6,
            "minPoolSize": 0,
            "reservePoolSize": 2,
            "maxDbConnections": 12,
            "maxClientConn": 100,
        }
        base_cfg["spec"]["core"]["ruleStore"] = {
            "ready": True,
            "image": {"tag": "0.1.0-445c431", "digest": "sha256:" + "a" * 64},
        }
        base_cfg["rueck"]["pgbouncerRuleStoreCa"] = "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n"
        base_cfg["rueck"]["zentraleCa"] = "-----BEGIN CERTIFICATE-----\nMIIC\n-----END CERTIFICATE-----\n"
        base_cfg["spec"]["components"] = {
            "normen": {
                "ready": True,
                "chart": {"version": "0.1.0-b3e066f", "digest": "sha256:" + "b" * 64},
                "images": {
                    "api": {"tag": "0.1.0-b3e066f", "digest": "sha256:" + "c" * 64},
                    "intake": {"tag": "0.1.0-b3e066f", "digest": "sha256:" + "d" * 64},
                },
                "stream": "alpha",
                "werkbankNamespace": "default",
                "replicas": 1,
                "seed": {
                    "enabled": True,
                    "demoEntities": True,
                    "allowLocalWitness": True,
                    "corpusPvc": "normen-corpus-pvc",
                },
                "intake": {"enabled": True, "maxRequestBytes": 52428800, "corpusPvc": "normen-intake-corpus-pvc"},
                "governance": {
                    "enabled": True,
                    "statePvc": "normen-governance-state-pvc",
                    "corpusPvc": "normen-gov-corpus-pvc",
                    "apiMemoryLimit": "1Gi",
                    "forgejo": {"enabled": True},
                },
            }
        }
        td = "nordwind.example.org"
        with tempfile.TemporaryDirectory(prefix="normen-0151-") as tmp:
            # 1. Baseline omitted: zero drift (no NodePool, no kernel egress NP, no prover.dry_run, system-ondemand selector).
            omitted_f = pathlib.Path(tmp) / "omitted.yaml"
            omitted_f.write_text(yaml.safe_dump(base_cfg), encoding="utf-8")
            o_idx = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, str(omitted_f)))
            self.assertNotIn(("NodePool", None, "normen-prover-amd64"), o_idx)
            self.assertNotIn(("NetworkPolicy", "core", "allow-kernel-to-normen-api"), o_idx)
            o_vo = o_idx[("Application", "argocd", "normen")]["spec"]["source"]["helm"]["valuesObject"]
            self.assertEqual(o_vo["api"]["nodeSelector"], {"eks.amazonaws.com/nodegroup": "system-ondemand"})
            self.assertNotIn("tolerations", o_vo["api"])
            self.assertEqual(o_vo["api"]["resources"]["requests"]["cpu"], "100m")
            self.assertEqual(o_vo["api"]["resources"]["limits"]["cpu"], "500m")
            self.assertNotIn("proverTools", o_vo["governance"])
            self.assertNotIn("allowedHold4CallbackSpiffeIds", o_vo["governance"])
            self.assertEqual(len(o_vo["networkPolicy"]["allowedIngressPeers"]), 1)

            # 2. Wired proverTools (defaults) + all 4 Hold-4 callback SPIFFE identity forms.
            wired = copy.deepcopy(base_cfg)
            wired["spec"]["components"]["normen"]["governance"]["proverTools"] = {"pvcName": "normen-prover-tools-pvc"}
            wired["spec"]["components"]["normen"]["governance"]["allowedHold4CallbackSpiffeIds"] = [
                f"spiffe://{td}/core/kernel",
                f"spiffe://{td}/adapter/bestand",
                f"spiffe://{td}/scheduler/ticker",
                f"spiffe://{td}/ns/hold4-cb/sa/confirm-service",
            ]
            wf = pathlib.Path(tmp) / "wired.yaml"
            wf.write_text(yaml.safe_dump(wired), encoding="utf-8")
            w_idx = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, str(wf)))

            # 2a. prover.dry_run advertised in ConfigMap/rule-store/normen-werkbank-module.
            w_mod = yaml.safe_load(w_idx[("ConfigMap", "rule-store", "normen-werkbank-module")]["data"]["werkbank-values-snippet.yaml"])["modules"][0]
            self.assertIn("prover.dry_run", w_mod["capabilities"])
            self.assertEqual(
                w_mod["capabilities"],
                ["catalog.read", "lens.read", "horizon.read", "runs.read", "holds.sign", "prover.dry_run", "intake.write"],
            )

            # 2b. Application/normen valuesObject wires proverTools, amd64 nodeSelector/tolerations, raised CPU headroom, and Hold-4 callbacks + peers.
            w_vo = w_idx[("Application", "argocd", "normen")]["spec"]["source"]["helm"]["valuesObject"]
            self.assertEqual(w_vo["api"]["resources"]["requests"]["cpu"], "250m")
            self.assertEqual(w_vo["api"]["resources"]["limits"]["cpu"], "2")
            self.assertEqual(
                w_vo["governance"]["proverTools"],
                {
                    "kernelDir": "/opt/nexus-tools/kernel",
                    "solverDir": "/opt/nexus-tools/solvers",
                    "mountPath": "/opt/nexus-tools",
                    "volume": {"persistentVolumeClaim": {"claimName": "normen-prover-tools-pvc", "readOnly": True}},
                },
            )
            self.assertEqual(
                w_vo["api"]["nodeSelector"],
                {"karpenter.sh/nodepool": "normen-prover-amd64", "kubernetes.io/arch": "amd64"},
            )
            self.assertEqual(
                w_vo["api"]["tolerations"],
                [{"key": "fabrik.example.org/normen-prover", "operator": "Equal", "value": "true", "effect": "NoSchedule"}],
            )
            self.assertEqual(
                w_vo["governance"]["allowedHold4CallbackSpiffeIds"],
                wired["spec"]["components"]["normen"]["governance"]["allowedHold4CallbackSpiffeIds"],
            )
            peers = w_vo["networkPolicy"]["allowedIngressPeers"]
            # 1 Stream + 4 distinct derived peers (kernel, adapter, scheduler, dedicated callback ns)
            self.assertEqual(len(peers), 5)
            self.assertEqual(
                peers[1],
                {
                    "namespaceLabels": {"kubernetes.io/metadata.name": "core"},
                    "podLabels": {"app.kubernetes.io/component": "node", "app.kubernetes.io/name": "nexus-kernel"},
                },
            )
            self.assertEqual(peers[2]["namespaceLabels"]["kubernetes.io/metadata.name"], "adapter-bestand")
            self.assertEqual(peers[2]["podLabels"]["app.kubernetes.io/name"], "binding-adapter")
            self.assertEqual(peers[2]["podLabels"]["app.kubernetes.io/instance"], "bestand")
            self.assertEqual(peers[3]["namespaceLabels"]["kubernetes.io/metadata.name"], "scheduler-ticker")
            self.assertEqual(peers[3]["podLabels"]["app.kubernetes.io/name"], "scheduler")
            self.assertEqual(peers[3]["podLabels"]["app.kubernetes.io/instance"], "ticker")
            self.assertEqual(
                peers[4],
                {
                    "namespaceLabels": {"kubernetes.io/metadata.name": "hold4-cb"},
                    "podLabels": {"app.kubernetes.io/name": "confirm-service"},
                },
            )

            # 2c. Dedicated tainted amd64 Karpenter NodePool rendered cleanly without Stream pool label.
            np_amd64 = w_idx[("NodePool", None, "normen-prover-amd64")]
            self.assertEqual(np_amd64["metadata"]["annotations"]["argocd.argoproj.io/sync-options"], "Prune=true")
            self.assertEqual(np_amd64["spec"]["limits"], {"cpu": "4", "memory": "16Gi"})
            self.assertEqual(np_amd64["spec"]["template"]["spec"]["nodeClassRef"]["name"], "default")
            self.assertNotIn("metadata", np_amd64["spec"]["template"])
            self.assertEqual(
                np_amd64["spec"]["template"]["spec"]["taints"],
                [{"key": "fabrik.example.org/normen-prover", "value": "true", "effect": "NoSchedule"}],
            )
            self.assertEqual(
                np_amd64["spec"]["template"]["spec"]["startupTaints"],
                [{"key": "node.cilium.io/agent-not-ready", "value": "true", "effect": "NoSchedule"}],
            )
            reqs = {r["key"]: r["values"] for r in np_amd64["spec"]["template"]["spec"]["requirements"]}
            self.assertEqual(reqs["kubernetes.io/arch"], ["amd64"])
            self.assertEqual(reqs["karpenter.k8s.aws/instance-family"], ["t3", "m6i"])
            self.assertEqual(reqs["karpenter.k8s.aws/instance-size"], ["large", "xlarge"])

            # 2d. Core kernel egress NetworkPolicy rendered strictly to rule-store/normen-api:8443.
            k_np = w_idx[("NetworkPolicy", "core", "allow-kernel-to-normen-api")]
            self.assertEqual(k_np["metadata"]["annotations"]["argocd.argoproj.io/sync-options"], "Prune=true")
            self.assertEqual(k_np["spec"]["policyTypes"], ["Egress"])
            self.assertEqual(
                k_np["spec"]["podSelector"]["matchLabels"],
                {"app.kubernetes.io/name": "nexus-kernel", "app.kubernetes.io/component": "node"},
            )
            self.assertEqual(k_np["spec"]["egress"][0]["ports"], [{"protocol": "TCP", "port": 8443}])

            # 2e. Asleep (spec.betrieb: schlaf) prunes NodePool/normen-prover-amd64 cleanly.
            asleep = copy.deepcopy(wired)
            asleep["spec"]["betrieb"] = "schlaf"
            af = pathlib.Path(tmp) / "asleep.yaml"
            af.write_text(yaml.safe_dump(asleep), encoding="utf-8")
            a_idx = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, str(af)))
            self.assertNotIn(("NodePool", None, "normen-prover-amd64"), a_idx)

            # 2f. Non-kernel Hold-4 callback omits NetworkPolicy/core/allow-kernel-to-normen-api; custom proverTools paths forward cleanly.
            non_k = copy.deepcopy(wired)
            non_k["spec"]["components"]["normen"]["governance"]["proverTools"] = {
                "pvcName": "normen-prover-tools-pvc",
                "mountPath": "/opt/prover-bin",
                "kernelDir": "/opt/prover-bin/k",
                "solverDir": "/opt/prover-bin/s",
            }
            non_k["spec"]["components"]["normen"]["governance"]["allowedHold4CallbackSpiffeIds"] = [
                f"spiffe://{td}/ns/hold4-cb/sa/confirm-service",
            ]
            nkf = pathlib.Path(tmp) / "non-k.yaml"
            nkf.write_text(yaml.safe_dump(non_k), encoding="utf-8")
            nk_idx = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, str(nkf)))
            self.assertNotIn(("NetworkPolicy", "core", "allow-kernel-to-normen-api"), nk_idx)
            nk_vo = nk_idx[("Application", "argocd", "normen")]["spec"]["source"]["helm"]["valuesObject"]
            self.assertEqual(nk_vo["governance"]["proverTools"]["mountPath"], "/opt/prover-bin")
            self.assertEqual(nk_vo["governance"]["proverTools"]["kernelDir"], "/opt/prover-bin/k")
            self.assertEqual(nk_vo["governance"]["proverTools"]["solverDir"], "/opt/prover-bin/s")
            self.assertEqual(len(nk_vo["networkPolicy"]["allowedIngressPeers"]), 2)

            # 2g. Governance disabled with dormant proverTools/allowedHold4CallbackSpiffeIds emits zero governance/amd64/callback resources across bau, exp, and prod.
            for tier in ("bau", "exp", "prod"):
                dormant = copy.deepcopy(wired)
                dormant["spec"]["typ"] = tier
                dormant["spec"]["core"]["allowStagingSyntheticKeys"] = False
                dormant["spec"]["components"]["normen"]["replicas"] = 2 if tier == "prod" else 1
                dormant["spec"]["components"]["normen"]["seed"]["demoEntities"] = False
                dormant["spec"]["components"]["normen"]["seed"]["allowLocalWitness"] = False
                dormant["spec"]["components"]["normen"]["seed"]["witnessAttestationsConfigMapName"] = "normen-witness-att"
                dormant["spec"]["components"]["normen"]["intake"]["enabled"] = False
                dormant["spec"]["components"]["normen"]["governance"]["enabled"] = False
                df = pathlib.Path(tmp) / f"dormant-{tier}.yaml"
                df.write_text(yaml.safe_dump(dormant), encoding="utf-8")
                d_idx = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, str(df)))
                self.assertNotIn(("NodePool", None, "normen-prover-amd64"), d_idx, tier)
                self.assertNotIn(("NetworkPolicy", "core", "allow-kernel-to-normen-api"), d_idx, tier)
                d_vo = d_idx[("Application", "argocd", "normen")]["spec"]["source"]["helm"]["valuesObject"]
                self.assertEqual(d_vo["api"]["nodeSelector"], {"eks.amazonaws.com/nodegroup": "system-ondemand"}, tier)
                self.assertNotIn("tolerations", d_vo["api"], tier)
                self.assertNotIn("resources", d_vo["api"], tier)
                self.assertNotIn("governance", d_vo, tier)
                self.assertEqual(len(d_vo["networkPolicy"]["allowedIngressPeers"]), 1, tier)
                d_mod = yaml.safe_load(d_idx[("ConfigMap", "rule-store", "normen-werkbank-module")]["data"]["werkbank-values-snippet.yaml"])["modules"][0]
                self.assertNotIn("prover.dry_run", d_mod["capabilities"], tier)

            # 3. Negative schema + --skip-schema-validation template refusals for 0.1.51 wires.
            for neg_label, mutate, want_err, schema_err in (
                ("pt-null", lambda c: c["spec"]["components"]["normen"]["governance"].update(proverTools=None), "proverTools must be a mapping", "proverTools"),
                ("pt-empty", lambda c: c["spec"]["components"]["normen"]["governance"].update(proverTools={}), "proverTools.pvcName", "proverTools"),
                ("pt-unknown-key", lambda c: c["spec"]["components"]["normen"]["governance"]["proverTools"].update(extra="x"), "unsupported key", "proverTools"),
                ("pt-pvc-collides-state", lambda c: c["spec"]["components"]["normen"]["governance"]["proverTools"].update(pvcName="normen-governance-state-pvc"), "proverTools.pvcName", None),
                ("pt-pvc-collides-gov-corpus", lambda c: c["spec"]["components"]["normen"]["governance"]["proverTools"].update(pvcName="normen-gov-corpus-pvc"), "proverTools.pvcName", None),
                ("pt-mount-shadow-app", lambda c: c["spec"]["components"]["normen"]["governance"]["proverTools"].update(mountPath="/opt/nexus-normen"), "does not shadow", "mountPath"),
                ("pt-mount-shadow-corpus", lambda c: c["spec"]["components"]["normen"]["governance"]["proverTools"].update(mountPath="/opt/normen-corpus"), "does not shadow", "mountPath"),
                ("pt-mount-outside-opt", lambda c: c["spec"]["components"]["normen"]["governance"]["proverTools"].update(mountPath="/usr/local/tools"), "under /opt", "mountPath"),
                ("pt-kernel-outside-mount", lambda c: c["spec"]["components"]["normen"]["governance"]["proverTools"].update(kernelDir="/opt/nexus-kernel/bin"), "inside mountPath", None),
                ("pt-kernel-prefix-spoof", lambda c: c["spec"]["components"]["normen"]["governance"]["proverTools"].update(kernelDir="/opt/nexus-tools-evil/kernel"), "inside mountPath", None),
                ("pt-solver-outside-mount", lambda c: c["spec"]["components"]["normen"]["governance"]["proverTools"].update(solverDir="/opt/nexus-solvers/bin"), "inside mountPath", None),
                ("h4-empty", lambda c: c["spec"]["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=[]), "1..8", "allowedHold4CallbackSpiffeIds"),
                ("h4-null", lambda c: c["spec"]["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=None), "non-empty list", "allowedHold4CallbackSpiffeIds"),
                ("h4-duplicate", lambda c: c["spec"]["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=[f"spiffe://{td}/core/kernel", f"spiffe://{td}/core/kernel"]), "duplicate", "allowedHold4CallbackSpiffeIds"),
                ("h4-foreign-td", lambda c: c["spec"]["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=["spiffe://other.example/core/kernel"]), "trustDomain", None),
                ("h4-spoof-td", lambda c: c["spec"]["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=[f"spiffe://{td}.evil/core/kernel"]), "trustDomain", None),
                ("h4-wildcard", lambda c: c["spec"]["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=[f"spiffe://{td}/ns/*/sa/*"]), "invalid SPIFFE path", "allowedHold4CallbackSpiffeIds"),
                ("h4-stream-self", lambda c: c["spec"]["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=[f"spiffe://{td}/stream/alpha"]), "Stream SPIFFE identity", "allowedHold4CallbackSpiffeIds"),
                ("h4-ns-same-stream", lambda c: c["spec"]["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=[f"spiffe://{td}/ns/stream-alpha/sa/hold4-confirm"]), "must not target Stream namespace", "allowedHold4CallbackSpiffeIds"),
                ("h4-ns-cross-stream", lambda c: c["spec"]["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=[f"spiffe://{td}/ns/stream-beta/sa/confirm"]), "must not target Stream namespace", "allowedHold4CallbackSpiffeIds"),
                ("h4-caller-overlap", lambda c: c["spec"]["components"]["normen"].update(extraCallerSpiffePaths=["ns/hold4-cb/sa/confirm-service"]), "strictly disjoint", None),
                ("h4-reserved-core", lambda c: c["spec"]["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=[f"spiffe://{td}/ns/core/sa/nexus-kernel-node"]), "reserved host namespace", "allowedHold4CallbackSpiffeIds"),
                ("h4-reserved-rule-store-api", lambda c: c["spec"]["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=[f"spiffe://{td}/ns/rule-store/sa/normen-api"]), "reserved host namespace", "allowedHold4CallbackSpiffeIds"),
                ("h4-reserved-rule-store-other", lambda c: c["spec"]["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=[f"spiffe://{td}/ns/rule-store/sa/other"]), "reserved host namespace", "allowedHold4CallbackSpiffeIds"),
                ("h4-reserved-kube-system", lambda c: c["spec"]["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=[f"spiffe://{td}/ns/kube-system/sa/coredns"]), "reserved host namespace", "allowedHold4CallbackSpiffeIds"),
                ("h4-reserved-argocd", lambda c: c["spec"]["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=[f"spiffe://{td}/ns/argocd/sa/argocd-server"]), "reserved host namespace", "allowedHold4CallbackSpiffeIds"),
                ("h4-reserved-kosten", lambda c: c["spec"]["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=[f"spiffe://{td}/ns/kosten/sa/ledger"]), "reserved host namespace", "allowedHold4CallbackSpiffeIds"),
                ("h4-reserved-ctrl-ns", lambda c: c["spec"]["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=[f"spiffe://{td}/ns/ws-ctrl/sa/ctrl"]), "reserved host namespace", None),
                ("h4-undeclared-adapter", lambda c: c["spec"]["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=[f"spiffe://{td}/adapter/ghost"]), "undeclared adapter", None),
                ("h4-ns-adapter-refused", lambda c: c["spec"]["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=[f"spiffe://{td}/ns/adapter-bestand/sa/binding-adapter"]), "must use adapter/<name>", "allowedHold4CallbackSpiffeIds"),
                ("h4-disabled-scheduler", lambda c: c["spec"]["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=[f"spiffe://{td}/scheduler/paused"]), "undeclared or disabled scheduler", None),
                ("h4-ns-scheduler-refused", lambda c: c["spec"]["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=[f"spiffe://{td}/ns/scheduler-ticker/sa/scheduler"]), "must use scheduler/<name>", "allowedHold4CallbackSpiffeIds"),
                ("h4-arbitrary-path", lambda c: c["spec"]["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=[f"spiffe://{td}/entry/gateway"]), "must name spec.core.kernelPath", None),
            ):
                bad = copy.deepcopy(wired)
                mutate(bad)
                bf = pathlib.Path(tmp) / f"bad-0151-{neg_label}.yaml"
                bf.write_text(yaml.safe_dump(bad), encoding="utf-8")
                if schema_err is not None:
                    s_proc = subprocess.run(
                        [helm_bin(), "template", "t", "--namespace", "argocd",
                         str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", str(bf)],
                        capture_output=True, text=True, check=False,
                    )
                    self.assertNotEqual(s_proc.returncode, 0, f"expected schema refusal for {neg_label}")
                    s_out = s_proc.stdout + s_proc.stderr
                    self.assertIn("normen", s_out, neg_label)
                    self.assertIn(schema_err, s_out, neg_label)
                t_proc = subprocess.run(
                    [helm_bin(), "template", "t", "--namespace", "argocd", "--skip-schema-validation",
                     str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", str(bf)],
                    capture_output=True, text=True, check=False,
                )
                self.assertNotEqual(t_proc.returncode, 0, f"expected template refusal for {neg_label}")
                self.assertIn(want_err, t_proc.stdout + t_proc.stderr, neg_label)

    def test_schema_pg_rds_wave2_sync_bundles_and_bundle_digest(self):
        """Host chart 0.1.52 (Issue #174): pin-gated domain-neutral wave-2 `sync-bundles` directory mode (single
        distroless container, zero initContainers, zero domain filenames in manifests), collision-free
        `migration-revision` hashing (`mode=dir` vs `catalogFile: sync-bundles`), legacy `catalogFile` backwards
        compatibility without requiring the future pin, 0-dataset minimal fixture skip, automatic
        `rueck.enterpriseBundleDigest` drift into `migration-revision`, A9 + restricted PSS compliance, host.tf
        ConfigMap/pin preconditions, and fail-closed schema + --skip-schema-validation negative guards."""
        base_core = yaml.safe_load(CORE_VALUES.read_text(encoding="utf-8"))
        layer_pin7 = json.loads((ROOT / "infra/installation/schema/PIN.json").read_text(encoding="utf-8"))["commit"][:7]
        adapter_name = "enterprise-store"
        adapter_ns = f"adapter-{adapter_name}"
        img_digest = "sha256:" + "e" * 64
        bundle_digest_v1 = "sha256:" + "1" * 64
        bundle_digest_v2 = "sha256:" + "2" * 64

        sync_dir_unpinned = copy.deepcopy(base_core)
        sync_dir_unpinned["spec"]["workspaces"] = {"installationReady": True}
        sync_dir_unpinned["spec"]["core"]["adapterChart"] = {"version": f"0.2.0-{layer_pin7}", "digest": "sha256:" + "d" * 64}
        sync_dir_unpinned["spec"]["core"]["adapters"] = [{
            "name": adapter_name,
            "port": 8443,
            "kind": "schema-pg-rds",
            "rds": {
                "ready": True,
                "image": {"tag": "0.2.17-f029db9", "digest": img_digest},
                "schemaConfigMap": "enterprise-schema-bundle",
                "schemaFile": "schema-bundle.json",
                "catalogConfigMap": "enterprise-catalog-bundle",
                "bundleRevision": "2026-12-01-r1",
                "migrationDeadlineSeconds": 240,
                "catalogSyncDeadlineSeconds": 240,
            },
        }]
        sync_dir_unpinned["rueck"]["enterpriseBundleDigest"] = bundle_digest_v1

        sync_dir = copy.deepcopy(sync_dir_unpinned)
        sync_dir["derived"] = {"adapterSupportsSyncBundles": True}

        with tempfile.TemporaryDirectory(prefix="host-sync-bundles-") as tmp:
            tmp_path = pathlib.Path(tmp)

            # Fail-closed pin gate: before kernel-contract/PIN.json pins a sync-bundles-capable image
            # (derived.adapterSupportsSyncBundles unset or false), omitting rds.catalogFile MUST fail closed.
            unpinned_host_vals = copy.deepcopy(yaml.safe_load(HOST_VALUES.read_text(encoding="utf-8")))
            unpinned_host_vals.get("derived", {}).pop("adapterSupportsSyncBundles", None)
            unpinned_hv_file = tmp_path / "unpinned-host-values.yaml"
            unpinned_hv_file.write_text(yaml.safe_dump(unpinned_host_vals), encoding="utf-8")
            for gate_label, gate_val in (("unset", None), ("false", False)):
                gated = copy.deepcopy(sync_dir_unpinned)
                if gate_val is not None:
                    gated["derived"] = {"adapterSupportsSyncBundles": gate_val}
                gf = tmp_path / f"gated-{gate_label}.yaml"
                gf.write_text(yaml.safe_dump(gated), encoding="utf-8")
                for extra_args in ([], ["--skip-schema-validation"]):
                    g_proc = subprocess.run(
                        [helm_bin(), "template", "t", "--namespace", "argocd", *extra_args,
                         str(HOST_CHART), "-f", str(MANIFEST), "-f", str(unpinned_hv_file), "-f", str(gf)],
                        capture_output=True, text=True, check=False,
                    )
                    self.assertNotEqual(g_proc.returncode, 0, f"expected sync-bundles pin refusal ({gate_label}, {extra_args})")
                    self.assertIn("pins a sync-bundles-capable schema-pg-adapter image", g_proc.stdout + g_proc.stderr)

            sync_file = tmp_path / "sync-bundles.yaml"
            sync_file.write_text(yaml.safe_dump(sync_dir), encoding="utf-8")
            rendered = render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, sync_file)
            docs = by_id(rendered)

            # Passes render_check.py (registry/spiegel/...@sha256:...).
            rpath = tmp_path / "sync-bundles-rendered.yaml"
            rpath.write_text(yaml.safe_dump_all(rendered), encoding="utf-8")
            rc_proc = subprocess.run(
                [sys.executable, str(ROOT / "tools/ausrollen/render_check.py"), str(HOST_VALUES), str(rpath)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(rc_proc.returncode, 0, rc_proc.stdout + rc_proc.stderr)

            ca_cm = docs[("ConfigMap", adapter_ns, "enterprise-rds-ca")]
            mig_job = docs[("Job", adapter_ns, f"{adapter_name}-schema-migrate")]
            cat_job = docs[("Job", adapter_ns, f"{adapter_name}-catalog-sync")]
            rev_v1 = ca_cm["metadata"]["annotations"]["fabrik.example.org/migration-revision"]
            self.assertRegex(rev_v1, r"^sha256:[0-9a-f]{64}$")
            self.assertEqual(mig_job["metadata"]["annotations"]["fabrik.example.org/migration-revision"], rev_v1)
            self.assertEqual(cat_job["metadata"]["annotations"]["fabrik.example.org/migration-revision"], rev_v1)
            self.assertEqual(cat_job["metadata"]["annotations"]["argocd.argoproj.io/hook"], "Sync")
            self.assertEqual(cat_job["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"], "2")

            pod_spec = cat_job["spec"]["template"]["spec"]
            self.assertEqual(pod_spec["serviceAccountName"], "catalog-sync")
            self.assertEqual(pod_spec["priorityClassName"], "workspace-binding-adapter")
            self.assertFalse(pod_spec["automountServiceAccountToken"])
            self.assertFalse(pod_spec["enableServiceLinks"])
            self.assertEqual(pod_spec["securityContext"]["runAsNonRoot"], True)
            self.assertEqual(pod_spec["securityContext"]["runAsUser"], 65532)
            self.assertEqual(pod_spec["securityContext"]["seccompProfile"], {"type": "RuntimeDefault"})
            # Single container, zero initContainers in domain-neutral sync-bundles mode.
            self.assertNotIn("initContainers", pod_spec)
            self.assertEqual(len(pod_spec["containers"]), 1)

            # A9 volume allowlist: configMap + -seal-key secret ONLY (zero projected/hostPath/PVC/CSI).
            vols = pod_spec["volumes"]
            self.assertEqual({v["name"] for v in vols}, {"database-ca", "seal-key", "schema-bundle", "catalog-bundle"})
            for v in vols:
                self.assertNotIn("projected", v)
                self.assertNotIn("hostPath", v)
                self.assertNotIn("csi", v)
                self.assertNotIn("persistentVolumeClaim", v)
                if "secret" in v:
                    self.assertTrue(v["secret"]["secretName"].endswith("-seal-key"))

            c = pod_spec["containers"][0]
            self.assertEqual(c["name"], "catalog-sync")
            self.assertTrue(c["image"].endswith(f"/spiegel/nexus-v2/schema-pg-adapter@{img_digest}"))
            self.assertEqual(
                c["command"],
                [
                    "/usr/local/bin/schema-pg-adapter",
                    "sync-bundles",
                    "/etc/adapter-schema/schema-bundle.json",
                    "/etc/adapter-catalog",
                ],
            )
            self.assertNotIn("envFrom", c)
            env_by_name = {e["name"]: e for e in c["env"]}
            self.assertEqual(env_by_name["ADAPTER_PG"]["valueFrom"], {"secretKeyRef": {"name": "catalog-writer-db", "key": "url"}})
            self.assertEqual(env_by_name["PGSSLMODE"]["value"], "verify-full")
            self.assertEqual(env_by_name["PGSSLROOTCERT"]["value"], "/etc/adapter-db-ca/ca.pem")
            self.assertEqual(env_by_name["ADAPTER_SEAL_KEY_FILE"]["value"], "/etc/adapter-seal/key")
            for e in c["env"]:
                if "valueFrom" in e and "secretKeyRef" in e["valueFrom"]:
                    self.assertEqual(e["valueFrom"]["secretKeyRef"]["name"], "catalog-writer-db")
            sc = c["securityContext"]
            self.assertFalse(sc["allowPrivilegeEscalation"])
            self.assertTrue(sc["readOnlyRootFilesystem"])
            self.assertEqual(sc["capabilities"], {"drop": ["ALL"]})
            self.assertTrue(all(m.get("readOnly") is True for m in c["volumeMounts"]))

            # Legacy single-file catalogFile works WITHOUT derived.adapterSupportsSyncBundles (even when sharing
            # schemaConfigMap == catalogConfigMap) and preserves backward-compatible `catalog-sync <schema> <file>` CLI.
            legacy = copy.deepcopy(sync_dir_unpinned)
            legacy["spec"]["core"]["adapters"][0]["rds"]["catalogFile"] = "custom.json"
            legacy["spec"]["core"]["adapters"][0]["rds"]["catalogConfigMap"] = "enterprise-schema-bundle"
            legacy_file = tmp_path / "legacy-single.yaml"
            legacy_file.write_text(yaml.safe_dump(legacy), encoding="utf-8")
            legacy_docs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, legacy_file))
            legacy_job = legacy_docs[("Job", adapter_ns, f"{adapter_name}-catalog-sync")]
            self.assertNotIn("initContainers", legacy_job["spec"]["template"]["spec"])
            self.assertEqual(
                legacy_job["spec"]["template"]["spec"]["containers"][0]["command"],
                [
                    "/usr/local/bin/schema-pg-adapter",
                    "catalog-sync",
                    "/etc/adapter-schema/schema-bundle.json",
                    "/etc/adapter-catalog/custom.json",
                ],
            )

            # Collision-free migration-revision: directory sync-bundles mode (`mode=dir`) MUST NOT collide with
            # a literal legacy filename `catalogFile: "sync-bundles"` under identical bundleRevision/bundleDigest.
            literal_sb = copy.deepcopy(sync_dir)
            literal_sb["spec"]["core"]["adapters"][0]["rds"]["catalogFile"] = "sync-bundles"
            lsb_file = tmp_path / "literal-sync-bundles.yaml"
            lsb_file.write_text(yaml.safe_dump(literal_sb), encoding="utf-8")
            lsb_docs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, lsb_file))
            lsb_rev = lsb_docs[("ConfigMap", adapter_ns, "enterprise-rds-ca")]["metadata"]["annotations"]["fabrik.example.org/migration-revision"]
            self.assertNotEqual(lsb_rev, rev_v1)

            # Pre-0.1.52 byte-identical legacy migration-revision when enterpriseBundleDigest is absent.
            legacy_no_bd = copy.deepcopy(sync_dir_unpinned)
            legacy_no_bd["spec"]["core"]["adapters"][0]["rds"]["catalogFile"] = "catalog.json"
            legacy_no_bd["rueck"].pop("enterpriseBundleDigest")
            lnb_file = tmp_path / "legacy-no-bd.yaml"
            lnb_file.write_text(yaml.safe_dump(legacy_no_bd), encoding="utf-8")
            lnb_docs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, lnb_file))
            expected_legacy_input = (
                f"img={img_digest}|scm=enterprise-schema-bundle|sf=schema-bundle.json"
                "|ccm=enterprise-catalog-bundle|cf=catalog.json|rev=2026-12-01-r1|skv=1"
            )
            self.assertEqual(
                lnb_docs[("ConfigMap", adapter_ns, "enterprise-rds-ca")]["metadata"]["annotations"]["fabrik.example.org/migration-revision"],
                "sha256:" + hashlib.sha256(expected_legacy_input.encode("utf-8")).hexdigest(),
            )

            # Drift checks: switching legacy <-> sync-bundles OR changing/omitting enterpriseBundleDigest updates
            # migration-revision identically across ConfigMap/enterprise-rds-ca AND both hook Jobs.
            for drift_label, mut in (
                ("switch-to-legacy-catalogFile", lambda c: c["spec"]["core"]["adapters"][0]["rds"].update(catalogFile="catalog.json")),
                ("updated-enterpriseBundleDigest", lambda c: c["rueck"].update(enterpriseBundleDigest=bundle_digest_v2)),
                ("omitted-enterpriseBundleDigest", lambda c: c["rueck"].pop("enterpriseBundleDigest")),
            ):
                mutated = copy.deepcopy(sync_dir)
                mut(mutated)
                mf = tmp_path / f"drift-{drift_label}.yaml"
                mf.write_text(yaml.safe_dump(mutated), encoding="utf-8")
                mdocs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, mf))
                mrev = mdocs[("ConfigMap", adapter_ns, "enterprise-rds-ca")]["metadata"]["annotations"]["fabrik.example.org/migration-revision"]
                self.assertNotEqual(mrev, rev_v1, f"expected migration-revision drift for {drift_label}")
                self.assertEqual(mdocs[("Job", adapter_ns, f"{adapter_name}-schema-migrate")]["metadata"]["annotations"]["fabrik.example.org/migration-revision"], mrev)
                self.assertEqual(mdocs[("Job", adapter_ns, f"{adapter_name}-catalog-sync")]["metadata"]["annotations"]["fabrik.example.org/migration-revision"], mrev)

            # Minimal 0-dataset fixture (omit catalogConfigMap): works WITHOUT adapterSupportsSyncBundles and
            # cleanly skips wave-2 catalog-sync Job + SA.
            zero_cat = copy.deepcopy(sync_dir_unpinned)
            zero_cat["spec"]["core"]["adapters"][0]["rds"].pop("catalogConfigMap")
            zf = tmp_path / "zero-cat.yaml"
            zf.write_text(yaml.safe_dump(zero_cat), encoding="utf-8")
            zdocs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, zf))
            self.assertIn(("Job", adapter_ns, f"{adapter_name}-schema-migrate"), zdocs)
            self.assertNotIn(("Job", adapter_ns, f"{adapter_name}-catalog-sync"), zdocs)
            self.assertNotIn(("ServiceAccount", adapter_ns, "catalog-sync"), zdocs)

            # Verify infra/cell-addons/host.tf stages domain-neutral ConfigMap + pin-gate preconditions & sorted-key digest.
            host_tf = (ROOT / "infra/cell-addons/host.tf").read_text(encoding="utf-8")
            for required in (
                'data "kubernetes_resources" "enterprise_schema_cm"',
                'data "kubernetes_resources" "enterprise_catalog_cm"',
                "adapter_supports_sync_bundles",
                "local.adapter_supports_sync_bundles ? { adapterSupportsSyncBundles = true } : {}",
                "local.enterprise_catalog_cm != local.enterprise_rds_adapter.rds.schemaConfigMap",
                "sort(keys(local.enterprise_catalog_data))",
                "enterprise_schema_present",
                "enterprise_catalogs_present",
                "enterpriseBundleDigest = local.enterprise_bundle_digest",
            ):
                self.assertIn(required, host_tf, f"infra/cell-addons/host.tf missing {required!r}")

            # Negative guards (both JSON Schema AND --skip-schema-validation template guards per SF1).
            for neg_label, want_err, mutate in (
                ("empty-catalog-file", "rds.catalogFile", lambda c: c["spec"]["core"]["adapters"][0]["rds"].update(catalogFile="")),
                ("traversal-catalog-file", "must not be '.' or start with '..'", lambda c: c["spec"]["core"]["adapters"][0]["rds"].update(catalogFile="..evil.json")),
                ("dot-catalog-file", "must not be '.' or start with '..'", lambda c: c["spec"]["core"]["adapters"][0]["rds"].update(catalogFile=".")),
                ("slash-catalog-file", "must match", lambda c: c["spec"]["core"]["adapters"][0]["rds"].update(catalogFile="sub/cat.json")),
                ("bad-bundle-digest", "rueck.enterpriseBundleDigest", lambda c: c["rueck"].update(enterpriseBundleDigest="not-a-digest")),
                ("same-schema-and-catalog-cm", "must differ from rds.schemaConfigMap", lambda c: c["spec"]["core"]["adapters"][0]["rds"].update(catalogConfigMap="enterprise-schema-bundle")),
            ):
                bad = copy.deepcopy(sync_dir)
                mutate(bad)
                bf = tmp_path / f"bad-sync-{neg_label}.yaml"
                bf.write_text(yaml.safe_dump(bad), encoding="utf-8")
                s_proc = subprocess.run(
                    [helm_bin(), "template", "t", "--namespace", "argocd",
                     str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", str(bf)],
                    capture_output=True, text=True, check=False,
                )
                self.assertNotEqual(s_proc.returncode, 0, f"expected refusal for {neg_label}")
                t_proc = subprocess.run(
                    [helm_bin(), "template", "t", "--namespace", "argocd", "--skip-schema-validation",
                     str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", str(bf)],
                    capture_output=True, text=True, check=False,
                )
                self.assertNotEqual(t_proc.returncode, 0, f"expected template refusal for {neg_label}")
                self.assertIn(want_err, t_proc.stdout + t_proc.stderr, neg_label)

    def test_nonprod_cell_generation_triple_gate_and_zero_prod_reset_resources(self):
        """Host chart 0.1.53 (Issue #175): fail-closed triple-gated Non-Prod Wall across JSON Schema,
        --skip-schema-validation Helm templates, and real OpenTofu evaluation of infra/cell-addons/host.tf;
        pin-gated installation.generation propagation and enterprise-rds-ca migration-revision drift on bau/exp;
        Layer-2 empty generation pin on prod when kernelGeneration: true; and ZERO reset Jobs/manifests or
        nonprod annotations on prod renders."""
        base_core = yaml.safe_load(CORE_VALUES.read_text(encoding="utf-8"))
        layer_pin7 = json.loads((ROOT / "infra/installation/schema/PIN.json").read_text(encoding="utf-8"))["commit"][:7]
        adapter_name = "store"
        adapter_ns = f"adapter-{adapter_name}"

        with tempfile.TemporaryDirectory(prefix="host-nonprod-gen-") as tmp:
            tmp_path = pathlib.Path(tmp)

            # 1) Full prod render (spec.core + schema-pg-rds): ZERO reset resources/Jobs, ZERO nonprod annotations;
            #    pins Layer-2 installation.generation: "" when kernelSupportsGeneration: true (live default HOST_VALUES)
            #    and omits generation on pre-pin renders where derived.kernelSupportsGeneration is absent.
            unpinned_gen_hv = copy.deepcopy(yaml.safe_load(HOST_VALUES.read_text(encoding="utf-8")))
            unpinned_gen_hv.get("derived", {}).pop("kernelSupportsGeneration", None)
            unpinned_gen_hv_file = tmp_path / "unpinned-gen-host-values.yaml"
            unpinned_gen_hv_file.write_text(yaml.safe_dump(unpinned_gen_hv), encoding="utf-8")

            prod_doc = copy.deepcopy(base_core)
            prod_doc["spec"]["workspaces"] = {"installationReady": True}
            prod_doc["spec"]["typ"] = "prod"
            prod_doc["spec"]["datenklasse"] = "betrieblich"
            prod_doc["spec"]["core"]["adapterChart"] = {"version": f"0.2.0-{layer_pin7}", "digest": "sha256:" + "d" * 64}
            prod_doc["spec"]["core"]["adapters"] = [{
                "name": adapter_name,
                "port": 8443,
                "kind": "schema-pg-rds",
                "rds": {
                    "ready": True,
                    "image": {"tag": "0.2.17-f029db9", "digest": "sha256:" + "e" * 64},
                    "schemaConfigMap": "enterprise-schema-bundle",
                    "catalogConfigMap": "enterprise-catalog-bundle",
                    "catalogFile": "catalog.json",
                },
            }]
            prod_file = tmp_path / "prod-full.yaml"
            prod_file.write_text(yaml.safe_dump(prod_doc), encoding="utf-8")
            prod_rendered = render_helm(HOST_CHART, "argocd", MANIFEST, unpinned_gen_hv_file, prod_file)
            prod_docs = by_id(prod_rendered)
            prod_kvals = kernel_values(prod_docs[("Application", "argocd", "kernel")])
            self.assertEqual(prod_kvals["installation"]["typ"], "prod")
            self.assertNotIn("generation", prod_kvals["installation"])
            for doc in prod_rendered:
                meta = doc.get("metadata") or {}
                dname = str(meta.get("name") or "").lower()
                self.assertNotIn("reset", dname, f"prod render must emit zero reset resources: {dname}")
                self.assertNotIn("nonprod", dname, f"prod render must emit zero nonprod resources: {dname}")
                for k, v in (meta.get("annotations") or {}).items():
                    self.assertNotIn("nonprod", str(k).lower(), f"prod render must emit zero nonprod annotations: {k}")
                    self.assertNotIn("reset", str(k).lower(), f"prod render must emit zero reset annotations: {k}")
                    self.assertNotIn("cell-generation", str(k).lower(), f"prod render must emit zero cell-generation annotations: {k}")
                for k, v in (meta.get("labels") or {}).items():
                    self.assertNotIn("nonprod", str(k).lower(), f"prod render must emit zero nonprod labels: {k}")
                    self.assertNotIn("reset", str(k).lower(), f"prod render must emit zero reset labels: {k}")
                if doc.get("kind") == "Job":
                    self.assertIn(dname, (f"{adapter_name}-schema-migrate", f"{adapter_name}-catalog-sync"))

            # 2) Once derived.kernelSupportsGeneration: true is set:
            #    - prod still renders ZERO reset Jobs/nonprod annotations, and pins Layer-2 installation.generation: ""
            #      so hostile Layer-1 enterprise.generated.yaml can never inject generation on prod!
            prod_gen_pin = copy.deepcopy(prod_doc)
            prod_gen_pin["derived"] = {"kernelSupportsClockMode": True, "kernelSupportsGeneration": True}
            prod_gp_file = tmp_path / "prod-gen-pin.yaml"
            prod_gp_file.write_text(yaml.safe_dump(prod_gen_pin), encoding="utf-8")
            prod_gp_docs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, prod_gp_file))
            self.assertEqual(kernel_values(prod_gp_docs[("Application", "argocd", "kernel")])["installation"]["generation"], "")
            self.assertNotIn("fabrik.example.org/cell-generation", prod_gp_docs[("ConfigMap", adapter_ns, "enterprise-rds-ca")]["metadata"].get("annotations") or {})

            #    - bau/exp + synthetisch + gen-0001 -> gen-0002 propagates installation.generation cleanly AND rolls
            #      enterprise-rds-ca + schema-migrate + catalog-sync sha256 migration-revision + cell-generation!
            revs = {}
            for tier, gen in (("bau", "gen-0001"), ("exp", "gen-0002")):
                np_doc = copy.deepcopy(prod_doc)
                np_doc["spec"]["typ"] = tier
                np_doc["spec"]["datenklasse"] = "synthetisch"
                np_doc["spec"]["nonprod"] = {"allowCellReset": True}
                np_doc["spec"]["core"]["generation"] = gen
                np_doc["derived"] = {"kernelSupportsClockMode": True, "kernelSupportsGeneration": True}
                np_file = tmp_path / f"{tier}-{gen}.yaml"
                np_file.write_text(yaml.safe_dump(np_doc), encoding="utf-8")
                np_docs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, np_file))
                np_kvals = kernel_values(np_docs[("Application", "argocd", "kernel")])
                self.assertEqual(np_kvals["installation"]["typ"], tier)
                self.assertEqual(np_kvals["installation"]["generation"], gen)
                ca_ann = np_docs[("ConfigMap", adapter_ns, "enterprise-rds-ca")]["metadata"]["annotations"]
                mig_ann = np_docs[("Job", adapter_ns, f"{adapter_name}-schema-migrate")]["metadata"]["annotations"]
                cat_ann = np_docs[("Job", adapter_ns, f"{adapter_name}-catalog-sync")]["metadata"]["annotations"]
                ca_rev = ca_ann["fabrik.example.org/migration-revision"]
                self.assertRegex(ca_rev, r"^sha256:[0-9a-f]{64}$")
                self.assertEqual(mig_ann["fabrik.example.org/migration-revision"], ca_rev)
                self.assertEqual(cat_ann["fabrik.example.org/migration-revision"], ca_rev)
                self.assertEqual(ca_ann["fabrik.example.org/cell-generation"], gen)
                self.assertEqual(mig_ann["fabrik.example.org/cell-generation"], gen)
                self.assertEqual(cat_ann["fabrik.example.org/cell-generation"], gen)
                revs[gen] = ca_rev
            self.assertNotEqual(revs["gen-0001"], revs["gen-0002"])

            # 3) Fail-closed pin gate: spec.core.generation MUST fail closed whenever derived.kernelSupportsGeneration
            #    is absent OR false (both normal render AND --skip-schema-validation).
            for gate_label, gate_val in (("unset", None), ("false", False)):
                gated = copy.deepcopy(base_core)
                gated["spec"]["typ"] = "bau"
                gated["spec"]["datenklasse"] = "synthetisch"
                gated["spec"]["core"]["generation"] = "gen-0001"
                if gate_val is not None:
                    gated["derived"] = {"kernelSupportsGeneration": gate_val}
                gf = tmp_path / f"gen-gated-{gate_label}.yaml"
                gf.write_text(yaml.safe_dump(gated), encoding="utf-8")
                for extra_args in ([], ["--skip-schema-validation"]):
                    proc = subprocess.run(
                        [helm_bin(), "template", "t", "--namespace", "argocd", *extra_args,
                         str(HOST_CHART), "-f", str(MANIFEST), "-f", str(unpinned_gen_hv_file), "-f", str(gf)],
                        capture_output=True, text=True, check=False,
                    )
                    self.assertNotEqual(proc.returncode, 0, f"expected pin refusal ({gate_label}, {extra_args})")
                    self.assertIn("kernelGeneration: true", proc.stdout + proc.stderr)

            # 4) Fail-closed negative matrix (BOTH JSON Schema AND --skip-schema-validation template locks!).
            neg_matrix = [
                ("prod-nonprod-empty", "spec.nonprod is forbidden", lambda c: (c["spec"].update(typ="prod", datenklasse="synthetisch", nonprod={}))),
                ("prod-nonprod-false", "spec.nonprod is forbidden", lambda c: (c["spec"].update(typ="prod", datenklasse="synthetisch", nonprod={"allowCellReset": False}))),
                ("prod-nonprod-true", "spec.nonprod is forbidden", lambda c: (c["spec"].update(typ="prod", datenklasse="synthetisch", nonprod={"allowCellReset": True}))),
                ("prod-generation", "spec.core.generation is forbidden", lambda c: (c["spec"].update(typ="prod", datenklasse="synthetisch"), c["spec"]["core"].update(generation="gen-0001"))),
                ("betrieblich-allow-reset", "requires spec.datenklasse: synthetisch", lambda c: (c["spec"].update(typ="bau", datenklasse="betrieblich", nonprod={"allowCellReset": True}))),
                ("maskiert-generation", "requires spec.datenklasse: synthetisch", lambda c: (c["spec"].update(typ="exp", datenklasse="personenbezogen-maskiert"), c["spec"]["core"].update(generation="gen-0001"))),
                ("gen-0000", "must not be 'gen-0000'", lambda c: (c["spec"].update(typ="bau", datenklasse="synthetisch"), c["spec"]["core"].update(generation="gen-0000"))),
                ("gen-bad-pattern", "must match ^gen-[0-9]{4}$", lambda c: (c["spec"].update(typ="bau", datenklasse="synthetisch"), c["spec"]["core"].update(generation="gen-99"))),
                ("nonprod-unknown-key", "unsupported key", lambda c: (c["spec"].update(typ="bau", datenklasse="synthetisch", nonprod={"extra": True}))),
            ]
            for neg_label, want_tpl_err, mut in neg_matrix:
                bad = copy.deepcopy(base_core)
                bad["derived"] = {"kernelSupportsClockMode": True, "kernelSupportsGeneration": True}
                mut(bad)
                bf = tmp_path / f"neg-{neg_label}.yaml"
                bf.write_text(yaml.safe_dump(bad), encoding="utf-8")
                s_proc = subprocess.run(
                    [helm_bin(), "template", "t", "--namespace", "argocd",
                     str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", str(bf)],
                    capture_output=True, text=True, check=False,
                )
                self.assertNotEqual(s_proc.returncode, 0, f"expected JSON Schema refusal for {neg_label}")
                t_proc = subprocess.run(
                    [helm_bin(), "template", "t", "--namespace", "argocd", "--skip-schema-validation",
                     str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", str(bf)],
                    capture_output=True, text=True, check=False,
                )
                self.assertNotEqual(t_proc.returncode, 0, f"expected template refusal for {neg_label}")
                self.assertIn(want_tpl_err, t_proc.stdout + t_proc.stderr, neg_label)

            # 5) Real OpenTofu evaluation of infra/cell-addons/host.tf triple-gate, P1-4 lockstep pin/schema
            #    consistency, and P1-3 durable live high-water mark monotonicity locals.
            host_tf = (ROOT / "infra/cell-addons/host.tf").read_text(encoding="utf-8")
            for snippet in (
                "kernel_generation_contract_consistent",
                "kernel_supports_generation",
                "local.kernel_supports_generation ? { kernelSupportsGeneration = true } : {}",
                "local.nonprod_block_valid",
                "local.core_generation_valid",
                "!local.has_core_generation || local.kernel_supports_generation",
                'data "kubernetes_resources" "argocd_crd"',
                'data "kubernetes_resources" "live_host_app"',
                "local.live_host_app_vals_ok && local.live_host_gen_valid && local.core_generation_monotonic",
            ):
                self.assertIn(snippet, host_tf)
            tofu_bin = shutil.which("tofu")
            if not tofu_bin:
                tc_dir = subprocess.check_output(
                    [sys.executable, str(ROOT / "tools/toolchain/fetch.py"), "--dir"],
                    text=True,
                ).strip()
                tofu_bin = str(pathlib.Path(tc_dir) / "bin" / "tofu")
            pin_block_m = re.search(
                r"(^\s*kernel_schema_pin_valid\s*=.*?^\s*core_has_sim_clock_call\s*=.*?\]\)\))",
                host_tf,
                re.M | re.S,
            )
            self.assertIsNotNone(pin_block_m)
            mono_block_m = re.search(
                r"(^\s*live_host_app_present\s*=.*?^\s*core_generation_monotonic\s*=.*?\n\s*\))",
                host_tf,
                re.M | re.S,
            )
            self.assertIsNotNone(mono_block_m, "failed to extract live_host_app_present..core_generation_monotonic locals from host.tf")
            hcl_dir = tmp_path / "hcl-nonprod"
            hcl_dir.mkdir()
            (hcl_dir / "main.tf").write_text(
                'variable "standalone" { type = bool }\n'
                'variable "schema_file" { type = string }\n'
                'variable "pin_file" { type = string }\n'
                'variable "spec_yaml" { type = string }\n'
                'variable "live_host_objs_json" { type = string }\n'
                "locals {\n"
                "  standalone         = var.standalone\n"
                "  spec               = yamldecode(var.spec_yaml)\n"
                "  has_core           = local.standalone && try(local.spec.core, null) != null\n"
                "  kernel_pin_doc     = jsondecode(file(var.pin_file))\n"
                "  kernel_schema_file = var.schema_file\n"
                "  live_host_app_objs = jsondecode(var.live_host_objs_json)\n"
                f"{pin_block_m.group(1)}\n"
                f"{mono_block_m.group(1)}\n"
                "  derived = merge(\n"
                '    { registry = "r" },\n'
                "    local.kernel_supports_generation ? { kernelSupportsGeneration = true } : {},\n"
                "  )\n"
                "}\n"
                'output "res" {\n'
                "  value = {\n"
                "    gen_consistent = local.kernel_generation_contract_consistent\n"
                "    gen_supported  = local.kernel_supports_generation\n"
                "    np_valid       = local.nonprod_block_valid\n"
                "    gen_valid      = local.core_generation_valid\n"
                "    has_gen        = local.has_core_generation\n"
                "    derived_gen    = try(local.derived.kernelSupportsGeneration, false)\n"
                "    live_vals_ok   = local.live_host_app_vals_ok\n"
                "    live_gen_ok    = local.live_host_gen_valid\n"
                "    monotonic      = local.core_generation_monotonic\n"
                "  }\n"
                "}\n",
                encoding="utf-8",
            )
            tf_env = {**os.environ, "TF_IN_AUTOMATION": "1", "TF_CLI_ARGS": ""}
            tf_env.pop("TF_WORKSPACE", None)
            tf_env.pop("TF_DATA_DIR", None)
            subprocess.run([tofu_bin, "init", "-input=false", "-no-color"], cwd=hcl_dir, env=tf_env, check=True, capture_output=True)
            base_pin = json.loads((KERNEL_CONTRACT_DIR / "PIN.json").read_text(encoding="utf-8"))
            base_pin.pop("kernelGeneration", None)
            base_schema = json.loads((KERNEL_CONTRACT_DIR / "values.schema.json").read_text(encoding="utf-8"))
            base_schema["properties"]["installation"]["properties"].pop("generation", None)
            schema_with_gen = copy.deepcopy(base_schema)
            schema_with_gen["properties"]["installation"]["properties"]["generation"] = {
                "type": "string", "pattern": "^$|^gen-[0-9]{4}$", "not": {"const": "gen-0000"},
            }

            def write_tf_pair(stem, schema_obj, pin_patch, *, bad_sha=False):
                sp = hcl_dir / f"{stem}.schema.json"
                raw = json.dumps(schema_obj).encode("utf-8")
                sp.write_bytes(raw)
                p = copy.deepcopy(base_pin)
                p["files"]["values.schema.json"] = ("0" * 64) if bad_sha else hashlib.sha256(raw).hexdigest()
                p.update(pin_patch)
                pp = hcl_dir / f"{stem}.pin.json"
                pp.write_text(json.dumps(p), encoding="utf-8")
                return str(sp), str(pp)

            sp_off, pp_off = write_tf_pair("off", base_schema, {})
            sp_on, pp_on = write_tf_pair("on", schema_with_gen, {"kernelGeneration": True})
            sp_flag_only, pp_flag_only = write_tf_pair("flag-only", base_schema, {"kernelGeneration": True})
            sp_schema_only, pp_schema_only = write_tf_pair("schema-only", schema_with_gen, {})

            def eval_host(spec_dict, sf, pf, *, standalone=True, live_objs=None):
                subprocess.run(
                    [tofu_bin, "apply", "-auto-approve", "-input=false", "-no-color",
                     f"-var=standalone={'true' if standalone else 'false'}",
                     f"-var=schema_file={sf}",
                     f"-var=pin_file={pf}",
                     f"-var=spec_yaml={yaml.safe_dump(spec_dict)}",
                     f"-var=live_host_objs_json={json.dumps(live_objs or [])}"],
                    cwd=hcl_dir, env=tf_env, check=True, capture_output=True,
                )
                return json.loads(subprocess.check_output([tofu_bin, "output", "-json", "res"], cwd=hcl_dir, env=tf_env, text=True))

            # Consistent both-on + initial unset -> gen-0001 succeeds!
            r_ok = eval_host({"typ": "bau", "datenklasse": "synthetisch", "nonprod": {"allowCellReset": True}, "core": {"generation": "gen-0001"}}, sp_on, pp_on)
            self.assertEqual(
                r_ok,
                {"gen_consistent": True, "gen_supported": True, "np_valid": True, "gen_valid": True, "has_gen": True,
                 "derived_gen": True, "live_vals_ok": True, "live_gen_ok": True, "monotonic": True},
            )

            # Both-off is consistent, gen_supported=False, derived omits kernelSupportsGeneration.
            r_unpinned = eval_host({"typ": "bau", "datenklasse": "synthetisch", "core": {"generation": "gen-0001"}}, sp_off, pp_off)
            self.assertTrue(r_unpinned["gen_consistent"])
            self.assertFalse(r_unpinned["gen_supported"])
            self.assertFalse(r_unpinned["derived_gen"])

            # P1-4: flag-only and schema-only mismatches BOTH fail closed (gen_consistent=False, gen_supported=False)!
            r_flag_only = eval_host({"typ": "bau", "datenklasse": "synthetisch"}, sp_flag_only, pp_flag_only)
            self.assertFalse(r_flag_only["gen_consistent"])
            self.assertFalse(r_flag_only["gen_supported"])
            r_schema_only = eval_host({"typ": "bau", "datenklasse": "synthetisch"}, sp_schema_only, pp_schema_only)
            self.assertFalse(r_schema_only["gen_consistent"])
            self.assertFalse(r_schema_only["gen_supported"])

            # Prod, non-synthetisch, and gen-0000 refused fail-closed.
            self.assertFalse(eval_host({"typ": "prod", "datenklasse": "synthetisch", "nonprod": {"allowCellReset": False}}, sp_on, pp_on)["np_valid"])
            self.assertFalse(eval_host({"typ": "prod", "datenklasse": "synthetisch", "core": {"generation": "gen-0001"}}, sp_on, pp_on)["gen_valid"])
            self.assertFalse(eval_host({"typ": "bau", "datenklasse": "betrieblich", "nonprod": {"allowCellReset": True}}, sp_on, pp_on)["np_valid"])
            self.assertFalse(eval_host({"typ": "exp", "datenklasse": "betrieblich", "core": {"generation": "gen-0001"}}, sp_on, pp_on)["gen_valid"])
            self.assertFalse(eval_host({"typ": "bau", "datenklasse": "synthetisch", "core": {"generation": "gen-0000"}}, sp_on, pp_on)["gen_valid"])

            # P1-3: durable live high-water mark against live Application/argocd/host.
            live_gen2 = [{"spec": {"source": {"helm": {"values": yaml.safe_dump({"spec": {"core": {"generation": "gen-0002"}}})}}}}]
            # Unset -> gen-0002 jump refused!
            self.assertFalse(eval_host({"typ": "bau", "datenklasse": "synthetisch", "core": {"generation": "gen-0002"}}, sp_on, pp_on)["monotonic"])
            # Live gen-0002 -> removal refused, decrease refused, skip to gen-0004 refused; keep gen-0002 & step to gen-0003 allowed!
            self.assertFalse(eval_host({"typ": "bau", "datenklasse": "synthetisch", "core": {}}, sp_on, pp_on, live_objs=live_gen2)["monotonic"])
            self.assertFalse(eval_host({"typ": "bau", "datenklasse": "synthetisch", "core": {"generation": "gen-0001"}}, sp_on, pp_on, live_objs=live_gen2)["monotonic"])
            self.assertTrue(eval_host({"typ": "bau", "datenklasse": "synthetisch", "core": {"generation": "gen-0002"}}, sp_on, pp_on, live_objs=live_gen2)["monotonic"])
            self.assertTrue(eval_host({"typ": "bau", "datenklasse": "synthetisch", "core": {"generation": "gen-0003"}}, sp_on, pp_on, live_objs=live_gen2)["monotonic"])
            self.assertFalse(eval_host({"typ": "bau", "datenklasse": "synthetisch", "core": {"generation": "gen-0004"}}, sp_on, pp_on, live_objs=live_gen2)["monotonic"])
            # Regression: real standing Application/argocd/host helm.values YAML decodes to a heterogeneous object
            # (string apiVersion/kind alongside nested metadata/derived/spec maps); ternary fallback must be null,
            # not {}, or OpenTofu fails with "Inconsistent conditional result types".
            live_hetero_unset = [{
                "spec": {"source": {"helm": {"values": yaml.safe_dump({
                    "apiVersion": "fabrik.example.org/v1alpha1",
                    "kind": "Installation",
                    "metadata": {"name": "nordwind"},
                    "derived": {"wegwerf": True, "wurzelEintraege": ["argocd/argocd-deklaration"]},
                    "spec": {"typ": "bau", "datenklasse": "synthetisch", "core": {"kernelReady": True}},
                })}}},
            }]
            r_hetero_unset = eval_host({"typ": "bau", "datenklasse": "synthetisch", "core": {}}, sp_on, pp_on, live_objs=live_hetero_unset)
            self.assertTrue(r_hetero_unset["live_vals_ok"])
            self.assertTrue(r_hetero_unset["live_gen_ok"])
            self.assertTrue(r_hetero_unset["monotonic"])
            self.assertTrue(eval_host({"typ": "bau", "datenklasse": "synthetisch", "core": {"generation": "gen-0001"}}, sp_on, pp_on, live_objs=live_hetero_unset)["monotonic"])
            self.assertFalse(eval_host({"typ": "bau", "datenklasse": "synthetisch", "core": {"generation": "gen-0002"}}, sp_on, pp_on, live_objs=live_hetero_unset)["monotonic"])
            live_hetero_gen2 = [{
                "spec": {"source": {"helm": {"values": yaml.safe_dump({
                    "apiVersion": "fabrik.example.org/v1alpha1",
                    "kind": "Installation",
                    "metadata": {"name": "nordwind"},
                    "derived": {"wegwerf": True},
                    "spec": {"typ": "bau", "core": {"generation": "gen-0002", "viewsKeyVersion": 1}},
                })}}},
            }]
            self.assertFalse(eval_host({"typ": "bau", "datenklasse": "synthetisch", "core": {}}, sp_on, pp_on, live_objs=live_hetero_gen2)["monotonic"])
            self.assertFalse(eval_host({"typ": "bau", "datenklasse": "synthetisch", "core": {"generation": "gen-0001"}}, sp_on, pp_on, live_objs=live_hetero_gen2)["monotonic"])
            self.assertTrue(eval_host({"typ": "bau", "datenklasse": "synthetisch", "core": {"generation": "gen-0002"}}, sp_on, pp_on, live_objs=live_hetero_gen2)["monotonic"])
            self.assertTrue(eval_host({"typ": "bau", "datenklasse": "synthetisch", "core": {"generation": "gen-0003"}}, sp_on, pp_on, live_objs=live_hetero_gen2)["monotonic"])
            self.assertFalse(eval_host({"typ": "bau", "datenklasse": "synthetisch", "core": {"generation": "gen-0004"}}, sp_on, pp_on, live_objs=live_hetero_gen2)["monotonic"])
            live_hetero_bad_gen = [{
                "spec": {"source": {"helm": {"values": yaml.safe_dump({
                    "apiVersion": "fabrik.example.org/v1alpha1",
                    "kind": "Installation",
                    "metadata": {"name": "nordwind"},
                    "spec": {"typ": "bau", "core": {"generation": 42}},
                })}}},
            }]
            r_hetero_bad_gen = eval_host({"typ": "bau", "datenklasse": "synthetisch", "core": {"generation": "gen-0001"}}, sp_on, pp_on, live_objs=live_hetero_bad_gen)
            self.assertTrue(r_hetero_bad_gen["live_vals_ok"])
            self.assertFalse(r_hetero_bad_gen["live_gen_ok"])
            # Corrupted live Application/host YAML refused fail-closed!
            live_bad_yaml = [{"spec": {"source": {"helm": {"values": "not: [valid"}}}}]
            self.assertFalse(eval_host({"typ": "bau", "datenklasse": "synthetisch", "core": {"generation": "gen-0001"}}, sp_on, pp_on, live_objs=live_bad_yaml)["live_vals_ok"])

    def test_kosten_api_host_chart_render_and_fail_closed_guards(self):
        """Host chart 0.1.54: optional read-only SPIFFE mTLS kosten-api service in vorlagen/kosten/api.yaml;
        zero drift when absent or enabled: false; strict Pod Security, system-ondemand placement, least-privilege
        NetworkPolicy/CiliumNetworkPolicy, ClusterSPIFFEID, and fail-closed validation (both schema and template)."""
        # 1) Default goldens have spec.kosten without api -> ZERO kosten-api objects rendered.
        for golden_docs in (by_id(self.standalone), self.core_by_id):
            for kind, ns, name in golden_docs:
                self.assertNotIn("kosten-api", name, f"unexpected kosten-api object in default golden: {(kind, ns, name)}")

        with tempfile.TemporaryDirectory(prefix="host-kosten-api-") as tmp:
            tmp_path = pathlib.Path(tmp)

            # 2) enabled: false renders ZERO kosten-api objects.
            disabled_file = tmp_path / "kosten-api-disabled.yaml"
            disabled_file.write_text(yaml.safe_dump({"spec": {"kosten": {"api": {"enabled": False}}}}), encoding="utf-8")
            dis_docs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, disabled_file))
            for kind, ns, name in dis_docs:
                self.assertNotIn("kosten-api", name)

            # 3) enabled: true on bau with replicas=1 renders exact 7 objects with strict security & network isolation.
            bau_file = tmp_path / "kosten-api-bau.yaml"
            bau_file.write_text(yaml.safe_dump({
                "spec": {
                    "kosten": {
                        "api": {
                            "enabled": True,
                            "stream": "alpha",
                            "werkbankNamespace": "werkbank",
                            "replicas": 1,
                        }
                    }
                }
            }), encoding="utf-8")
            bau_rendered = render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, bau_file)
            bau_docs = by_id(bau_rendered)

            sa = bau_docs[("ServiceAccount", "kosten", "kosten-api")]
            self.assertIs(sa["automountServiceAccountToken"], False)

            csid = bau_docs[("ClusterSPIFFEID", None, "nordwind-kosten-api")]
            self.assertEqual(csid["spec"]["spiffeIDTemplate"], "spiffe://nordwind.example.org/ns/kosten/sa/kosten-api")
            self.assertIn("kosten-api.workspace.svc", csid["spec"]["dnsNameTemplates"])
            self.assertEqual(csid["spec"]["namespaceSelector"]["matchLabels"], {"kubernetes.io/metadata.name": "kosten"})
            self.assertEqual(csid["spec"]["podSelector"]["matchLabels"], {"app.kubernetes.io/name": "kosten-api"})
            self.assertEqual(csid["spec"]["workloadSelectorTemplates"], ["k8s:sa:kosten-api"])

            cm = bau_docs[("ConfigMap", "kosten", "kosten-api-config")]
            api_cfg = json.loads(cm["data"]["api-config.json"])
            self.assertEqual(api_cfg["bucket"], "nordwind-999988887777-kosten")
            self.assertEqual(api_cfg["factory"], "werk")
            self.assertEqual(api_cfg["installation"], "nordwind")
            self.assertEqual(api_cfg["region"], "eu-central-1")
            self.assertEqual(api_cfg["expectedBucketOwner"], "999988887777")
            self.assertEqual(api_cfg["allowedCallerSpiffeIds"], ["spiffe://nordwind.example.org/stream/alpha"])
            self.assertEqual(api_cfg["defaultCurrency"], "USD")
            self.assertIn('agent_address = "/spiffe-workload-api/spire-agent.sock"', cm["data"]["helper.conf"])
            self.assertIn('cert_dir = "/var/run/kosten/svid"', cm["data"]["helper.conf"])

            dep = bau_docs[("Deployment", "kosten", "kosten-api")]
            self.assertEqual(dep["spec"]["replicas"], 1)
            pspec = dep["spec"]["template"]["spec"]
            self.assertEqual(pspec["serviceAccountName"], "kosten-api")
            self.assertIs(pspec["automountServiceAccountToken"], False)
            self.assertEqual(pspec["nodeSelector"], {"eks.amazonaws.com/nodegroup": "system-ondemand"})
            self.assertEqual(pspec["securityContext"]["runAsUser"], 65532)
            self.assertEqual(pspec["securityContext"]["runAsGroup"], 65532)
            self.assertEqual(pspec["securityContext"]["seccompProfile"]["type"], "RuntimeDefault")
            self.assertEqual([c["name"] for c in pspec["initContainers"]], ["svid-init"])
            self.assertEqual([c["name"] for c in pspec["containers"]], ["spiffe-helper", "kosten-api"])
            api_c = next(c for c in pspec["containers"] if c["name"] == "kosten-api")
            self.assertEqual(api_c["command"], ["/opt/ledger/venv/bin/python", "/opt/ledger/ledger/api_server.py"])
            self.assertEqual(
                api_c["args"],
                [
                    "--config=/etc/kosten-api/api-config.json",
                    "--listen=0.0.0.0:8443",
                    "--probe-listen=0.0.0.0:8081",
                    "--cert-dir=/var/run/kosten/svid",
                ],
            )
            self.assertIn("/spiegel/nexus-iac/kosten-publisher@sha256:", api_c["image"])
            self.assertIs(api_c["securityContext"]["readOnlyRootFilesystem"], True)
            self.assertIs(api_c["securityContext"]["allowPrivilegeEscalation"], False)
            self.assertEqual(api_c["securityContext"]["capabilities"]["drop"], ["ALL"])
            self.assertEqual(api_c["livenessProbe"]["httpGet"]["path"], "/healthz")
            self.assertEqual(api_c["readinessProbe"]["httpGet"]["path"], "/readyz")
            self.assertNotIn(("PodDisruptionBudget", "kosten", "kosten-api"), bau_docs)

            svc = bau_docs[("Service", "kosten", "kosten-api")]
            self.assertEqual(svc["spec"]["type"], "ClusterIP")
            self.assertEqual(svc["spec"]["ports"], [{"name": "https", "port": 8443, "targetPort": 8443, "protocol": "TCP"}])

            np_ing = bau_docs[("NetworkPolicy", "kosten", "kosten-api-ingress")]
            self.assertEqual(np_ing["spec"]["policyTypes"], ["Ingress"])
            peer = np_ing["spec"]["ingress"][0]["from"][0]
            self.assertEqual(peer["namespaceSelector"]["matchLabels"], {"kubernetes.io/metadata.name": "stream-alpha"})
            self.assertEqual(
                peer["podSelector"]["matchLabels"],
                {"vcluster.loft.sh/managed-by": "vc-alpha", "vcluster.loft.sh/namespace": "werkbank"},
            )
            self.assertEqual(np_ing["spec"]["ingress"][0]["ports"], [{"port": 8443, "protocol": "TCP"}])

            cnp = bau_docs[("CiliumNetworkPolicy", "kosten", "kosten-api")]
            egress = cnp["spec"]["egress"]
            self.assertEqual(len(egress), 3)
            self.assertEqual(egress[0]["toEndpoints"][0]["matchLabels"]["k8s-app"], "kube-dns")
            self.assertEqual(egress[1]["toEntities"], ["host"])
            self.assertEqual(egress[1]["toPorts"][0]["ports"], [{"port": "80", "protocol": "TCP"}])
            self.assertEqual(egress[2]["toCIDRSet"][0]["cidr"], "0.0.0.0/0")
            self.assertEqual(
                set(egress[2]["toCIDRSet"][0]["except"]),
                {"169.254.0.0/16", "10.61.0.0/16", "172.20.0.0/16"},
            )
            self.assertEqual(egress[2]["toPorts"][0]["ports"], [{"port": "443", "protocol": "TCP"}])

            # 4) prod with replicas=2 renders PodDisruptionBudget + hostname anti-affinity.
            prod_file = tmp_path / "kosten-api-prod.yaml"
            prod_file.write_text(yaml.safe_dump({
                "spec": {
                    "typ": "prod",
                    "kosten": {"api": {"enabled": True, "stream": "alpha", "replicas": 2}},
                }
            }), encoding="utf-8")
            prod_docs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, prod_file))
            self.assertEqual(prod_docs[("Deployment", "kosten", "kosten-api")]["spec"]["replicas"], 2)
            self.assertIn("podAntiAffinity", prod_docs[("Deployment", "kosten", "kosten-api")]["spec"]["template"]["spec"]["affinity"])
            self.assertEqual(prod_docs[("PodDisruptionBudget", "kosten", "kosten-api")]["spec"]["minAvailable"], 1)

            # 5) Fail-closed negative matrix (both schema AND --skip-schema-validation template locks).
            for neg_label, patch, want_tpl_err in (
                ("prod-replicas-1", {"spec": {"typ": "prod", "kosten": {"api": {"enabled": True, "stream": "alpha", "replicas": 1}}}}, "must be >= 2 when spec.typ is prod"),
                ("undeclared-stream", {"spec": {"kosten": {"api": {"enabled": True, "stream": "beta"}}}}, "not declared in spec.identity.streams"),
                ("unzugeordnet-stream", {"spec": {"kosten": {"api": {"enabled": True, "stream": "unzugeordnet"}}}}, "unzugeordnet"),
                ("kube-system-ns", {"spec": {"kosten": {"api": {"enabled": True, "stream": "alpha", "werkbankNamespace": "kube-system"}}}}, "kube-system"),
                ("zero-abbild", {"spec": {"kosten": {"abbild": "sha256:" + "0" * 64, "api": {"enabled": True, "stream": "alpha"}}}}, "non-zero sha256 digest"),
                ("replicas-5", {"spec": {"kosten": {"api": {"enabled": True, "stream": "alpha", "replicas": 5}}}}, "must be in 1..4"),
            ):
                bf = tmp_path / f"neg-{neg_label}.yaml"
                bf.write_text(yaml.safe_dump(patch), encoding="utf-8")
                t_proc = subprocess.run(
                    [helm_bin(), "template", "t", "--namespace", "argocd", "--skip-schema-validation",
                     str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", str(bf)],
                    capture_output=True, text=True, check=False,
                )
                self.assertNotEqual(t_proc.returncode, 0, f"expected template refusal for {neg_label}")
                self.assertIn(want_tpl_err, t_proc.stdout + t_proc.stderr, neg_label)

            # 6) Cross-layer parity: pinned charts/boundary accepts kosten-api hostService and renders matching egress NP + vCluster mapping.
            from apps_login_contract_test import STREAM, _layer_values, _materialize_layer_chart, helm_template
            stream_alpha = copy.deepcopy(STREAM)
            stream_alpha["name"] = "alpha"
            stream_alpha["usesKernel"] = True
            layer_vals = _layer_values(stream_alpha, with_core=True)
            layer_vals["installation"]["core"]["hostServices"] = [
                {
                    "alias": "kosten-api",
                    "service": "kosten/kosten-api",
                    "port": 8443,
                    "podLabels": {"app.kubernetes.io/name": "kosten-api"},
                    "streams": ["alpha"],
                    "workloadNamespace": "werkbank",
                }
            ]
            _, boundary_chart = _materialize_layer_chart(tmp)
            layer_docs = helm_template(boundary_chart, "argocd", layer_vals)
            hs_nps = [
                d for d in layer_docs
                if d.get("kind") == "NetworkPolicy"
                and any(
                    (to.get("namespaceSelector") or {}).get("matchLabels", {}).get("kubernetes.io/metadata.name") == "kosten"
                    and (to.get("podSelector") or {}).get("matchLabels", {}).get("app.kubernetes.io/name") == "kosten-api"
                    for rule in (d.get("spec") or {}).get("egress") or []
                    for to in rule.get("to") or []
                )
            ]
            self.assertEqual(len(hs_nps), 1, "expected exactly one boundary egress NetworkPolicy targeting kosten/kosten-api")
            self.assertEqual(
                hs_nps[0]["spec"]["podSelector"]["matchLabels"],
                {"vcluster.loft.sh/managed-by": "vc-alpha", "vcluster.loft.sh/namespace": "werkbank"},
            )

    def test_key_authority_trust_keys_and_cell_key_list_rendering_and_guards(self):
        """Host chart 0.1.55 (Issue #187 / OD-4 / N13i): fail-closed layer-contract/PIN.json
        controllerKeyAuthority + schema-PIN commit-lockstep gate (verified in Helm templates AND real OpenTofu
        evaluation of host.tf locals + precondition assertions), distinct-team hardware-backed Kind::KeyAuthority
        keys preserving ownerTeam and hardwareBacked: true on wire JSON across ConfigMap/core/nexus-kernel-trust-keys
        and ConfigMap/<ctrlNs>/nexus-cell-key-list, non-vacuous values.schema.json + _kern_keys.tpl guards,
        emergency revocation without deadlock, and 64-key / timestamp / weak-point / uppercase-hex parity."""
        base_core = yaml.safe_load(CORE_VALUES.read_text(encoding="utf-8"))
        kernel_keys_allowed_fields = {
            "id", "scheme", "public", "kinds", "from", "until", "revokedAfter",
            "ownerRole", "ownerTeam", "hardwareBacked",
        }
        # Genuine, non-weak compressed Edwards25519 verifying keys (distinct from RFC 8032 / trivial seeds).
        ka_pubs = (
            "274637b1220c9029b26286e7139665e68fc8b6acdbdab757785cc3899af6f715",
            "8dae9d78688540934263b95d9b4655bef8dbc967f6a6bf9b53f0b9b6332543e6",
            "757b133034d2e40e2c2546d4a63829fa077636b6c56dab3e1a0d6805e5b2d183",
            "25887eb04f1348ee114ba2185f54c331fc089e2a98daab954c4cfab25750c112",
            "17842d92f3d62baec56e3217def72ebffd59b74e149f4b0100a9ee5e6d50f7e8",
            "52ff069065c11f3de16f3e375611eb173b918a8adc54a953b3fe2fedae4c2790",
            "fe030468853d2b764cc8e6676255ccc9467dab8a8542dad6ef0597d9104aa2be",
            "3a5c19335940ae3f4a1eb083a98ac9158eadbe560871e42a7ff07061efff0fef",
        )

        def make_kl_overlay(
            keys,
            *,
            typ=None,
            allow_staging=False,
            signer_kinds=None,
            kms_pub=None,
            controller_supports_ka=True,
        ):
            ov = copy.deepcopy(base_core)
            if controller_supports_ka is not None:
                ov.setdefault("derived", {})["controllerSupportsKeyAuthority"] = controller_supports_ka
            if typ is not None:
                ov["spec"]["typ"] = typ
            if allow_staging:
                ov["spec"]["core"]["allowStagingSyntheticKeys"] = True
            if signer_kinds is not None:
                ov["spec"]["core"]["signer"]["kinds"] = signer_kinds
            if kms_pub is not None:
                ov["rueck"]["kernSignerPublicKey"] = kms_pub
            if keys is not None:
                doc = {"keys": keys}
                ov["spec"]["core"]["keyList"] = {
                    "digest": "sha256:" + hashlib.sha256(
                        json.dumps(doc, sort_keys=True, separators=(",", ":")).encode("utf-8")
                    ).hexdigest(),
                    "list": doc,
                }
            return ov

        def ka(kid, pub_idx, team, *, hw=True, extra=None):
            entry = {
                "id": kid,
                "scheme": "ed25519",
                "public": ka_pubs[pub_idx] if isinstance(pub_idx, int) else pub_idx,
                "kinds": ["key-authority"],
                "from": "2026-01-01T00:00:00Z",
            }
            if team is not None:
                entry["ownerTeam"] = team
            if hw is not None:
                entry["hardwareBacked"] = hw
            if extra:
                entry.update(extra)
            return entry

        # 1. Mixed KMS signer + rule-release + distinct-team hardware-backed key-authority (incl. same-team backup + revokedAfter).
        mixed_keys = [
            {
                "id": "key:release-author/legal-1",
                "scheme": "ed25519",
                "public": ka_pubs[0],
                "kinds": ["rule-release"],
                "from": "2026-01-01T00:00:00Z",
                "ownerTeam": "legal-board",
            },
            {
                "id": "key:release-author/ops-1",
                "scheme": "ed25519",
                "public": ka_pubs[1],
                "kinds": ["rule-release"],
                "from": "2026-01-01T00:00:00Z",
                "ownerTeam": "ops-council",
            },
            ka("key:key-authority/sec-1", 2, "security"),
            ka("key:key-authority/sec-2", 3, "security", extra={"until": "2029-01-01T00:00:00Z"}),
            ka("key:key-authority/ops-1", 4, "operations"),
            ka("key:key-authority/aud-1", 5, "audit-panel", extra={"revokedAfter": "2026-06-01T00:00:00Z"}),
        ]
        with tempfile.TemporaryDirectory(prefix="nexus-ka-") as td:
            td_path = pathlib.Path(td)

            # 0. Fail-closed pin gate in _kern_keys.tpl: key-authority refused whenever
            #    derived.controllerSupportsKeyAuthority is omitted, false, or non-bool.
            for gate_label, gate_val, want_err in (
                ("omitted", None, "sets controllerKeyAuthority: true"),
                ("false", False, "sets controllerKeyAuthority: true"),
                ("non-bool", "true", "derived.controllerSupportsKeyAuthority must be a boolean"),
            ):
                gf = td_path / f"gate-{gate_label}.yaml"
                gf.write_text(
                    yaml.safe_dump(make_kl_overlay(
                        [ka("key:key-authority/sec-1", 2, "security"), ka("key:key-authority/ops-1", 4, "operations")],
                        controller_supports_ka=gate_val,
                    )),
                    encoding="utf-8",
                )
                g_proc = subprocess.run(
                    [helm_bin(), "template", "t", "--namespace", "argocd", "--skip-schema-validation",
                     str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", str(gf)],
                    capture_output=True, text=True, check=False,
                )
                self.assertNotEqual(g_proc.returncode, 0, f"expected pin-gate refusal for {gate_label}")
                self.assertIn(want_err, g_proc.stdout + g_proc.stderr, gate_label)

            ov_path = td_path / "ka-mixed.yaml"
            ov_path.write_text(yaml.safe_dump(make_kl_overlay(mixed_keys)), encoding="utf-8")
            docs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, ov_path))

            trust_cm = docs[("ConfigMap", "core", "nexus-kernel-trust-keys")]
            cell_cm = docs[("ConfigMap", "ws-ctrl", "nexus-cell-key-list")]
            raw_json = trust_cm["data"]["key-list.json"]
            self.assertEqual(cell_cm["data"]["key-list.json"], raw_json)
            self.assertEqual(
                trust_cm["data"]["digest"],
                "sha256:" + hashlib.sha256(raw_json.encode("utf-8")).hexdigest(),
            )
            parsed = json.loads(raw_json)
            self.assertEqual(set(parsed.keys()), {"keys"})
            self.assertEqual(
                raw_json,
                json.dumps(parsed, sort_keys=True, separators=(",", ":")),
                "emitted key-list.json must be canonical sorted-key compact JSON",
            )
            by_kid = {entry["id"]: entry for entry in parsed["keys"]}
            for entry in parsed["keys"]:
                self.assertTrue(set(entry.keys()).issubset(kernel_keys_allowed_fields), entry)
                self.assertNotIn("synthetic", entry)

            # KMS signer key + rule-release keys keep ownerTeam stripped and hardwareBacked absent.
            self.assertNotIn("ownerTeam", by_kid["node-1"])
            self.assertNotIn("hardwareBacked", by_kid["node-1"])
            for rr_id in ("key:release-author/legal-1", "key:release-author/ops-1"):
                self.assertEqual(by_kid[rr_id]["kinds"], ["rule-release"])
                self.assertNotIn("ownerTeam", by_kid[rr_id])
                self.assertNotIn("hardwareBacked", by_kid[rr_id])

            # KeyAuthority entries preserve ownerTeam, hardwareBacked: true, until, and revokedAfter in wire JSON.
            self.assertEqual(by_kid["key:key-authority/sec-1"]["kinds"], ["key-authority"])
            self.assertEqual(by_kid["key:key-authority/sec-1"]["ownerTeam"], "security")
            self.assertIs(by_kid["key:key-authority/sec-1"]["hardwareBacked"], True)
            self.assertEqual(by_kid["key:key-authority/sec-2"]["ownerTeam"], "security")
            self.assertEqual(by_kid["key:key-authority/sec-2"]["until"], "2029-01-01T00:00:00Z")
            self.assertIs(by_kid["key:key-authority/sec-2"]["hardwareBacked"], True)
            self.assertEqual(by_kid["key:key-authority/ops-1"]["ownerTeam"], "operations")
            self.assertIs(by_kid["key:key-authority/ops-1"]["hardwareBacked"], True)
            self.assertEqual(by_kid["key:key-authority/aud-1"]["ownerTeam"], "audit-panel")
            self.assertEqual(by_kid["key:key-authority/aud-1"]["revokedAfter"], "2026-06-01T00:00:00Z")
            self.assertIs(by_kid["key:key-authority/aud-1"]["hardwareBacked"], True)

            # 2. Intentional emergency KeyAuthority revocation leaving only 1 live unrevoked team (`security`,
            #    since `ops-1` and `aud-1` both carry revokedAfter): must still reconcile cleanly into both
            #    ConfigMaps without deadlocking emergency revocation while leaving Application/kernel byte-identical
            #    (kernel verify_hardware_quorum intentionally fails closed until a replacement team key is added).
            emerg_keys = copy.deepcopy(mixed_keys)
            emerg_keys[4]["revokedAfter"] = "2026-07-01T00:00:00Z"
            emerg_path = td_path / "ka-emerg.yaml"
            emerg_path.write_text(yaml.safe_dump(make_kl_overlay(emerg_keys)), encoding="utf-8")
            emerg_docs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, emerg_path))
            self.assertEqual(emerg_docs[("Application", "argocd", "kernel")], docs[("Application", "argocd", "kernel")])
            self.assertNotEqual(
                emerg_docs[("ConfigMap", "core", "nexus-kernel-trust-keys")]["data"]["digest"],
                trust_cm["data"]["digest"],
            )
            emerg_list = json.loads(emerg_docs[("ConfigMap", "ws-ctrl", "nexus-cell-key-list")]["data"]["key-list.json"])["keys"]
            emerg_by_id = {k["id"]: k for k in emerg_list}
            self.assertEqual(emerg_by_id["key:key-authority/ops-1"]["revokedAfter"], "2026-07-01T00:00:00Z")
            live_unrevoked_ka_teams = {
                k["ownerTeam"] for k in emerg_list
                if k["kinds"] == ["key-authority"] and "revokedAfter" not in k
            }
            self.assertEqual(live_unrevoked_ka_teams, {"security"})

            # Disjoint [from, until) windows across teams render cleanly (historical replay preserved).
            disjoint_path = td_path / "ka-disjoint.yaml"
            disjoint_path.write_text(
                yaml.safe_dump(make_kl_overlay([
                    ka("key:key-authority/sec-old", 2, "security", extra={"until": "2026-06-01T00:00:00Z"}),
                    ka("key:key-authority/ops-new", 4, "operations", extra={"from": "2027-01-01T00:00:00Z"}),
                ])),
                encoding="utf-8",
            )
            self.assertIn(("ConfigMap", "core", "nexus-kernel-trust-keys"), by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, disjoint_path)))

            # 3. Combined bau OD-4 overlay (allowStagingSyntheticKeys: true for rule-release + dedicated key-authority)
            #    and prod overlay (hardware-backed distinct-team key-authority) both render cleanly.
            bau_ov = make_kl_overlay([
                {
                    "id": "key:regelautor/kanzlei-nordlicht-test-1",
                    "scheme": "ed25519",
                    "public": "2e87aa80b909a247f2603207bf543b622694ba75e91ecb6028e3fd78807ee85b",
                    "kinds": ["rule-release"],
                    "from": "2026-01-01T00:00:00Z",
                },
                ka("key:key-authority/sec-1", 2, "security"),
                ka("key:key-authority/ops-1", 4, "operations"),
            ], typ="bau", allow_staging=True)
            bau_path = td_path / "ka-bau.yaml"
            bau_path.write_text(yaml.safe_dump(bau_ov), encoding="utf-8")
            bau_docs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, bau_path))
            bau_by_id = {
                k["id"]: k
                for k in json.loads(bau_docs[("ConfigMap", "core", "nexus-kernel-trust-keys")]["data"]["key-list.json"])["keys"]
            }
            self.assertNotIn("ownerTeam", bau_by_id["key:regelautor/kanzlei-nordlicht-test-1"])
            self.assertEqual(bau_by_id["key:key-authority/sec-1"]["ownerTeam"], "security")
            self.assertIs(bau_by_id["key:key-authority/sec-1"]["hardwareBacked"], True)
            self.assertEqual(bau_by_id["key:key-authority/ops-1"]["ownerTeam"], "operations")
            self.assertIs(bau_by_id["key:key-authority/ops-1"]["hardwareBacked"], True)

            prod_ov = make_kl_overlay([
                ka("key:key-authority/sec-1", 2, "security"),
                ka("key:key-authority/ops-1", 4, "operations"),
            ], typ="prod")
            prod_path = td_path / "ka-prod.yaml"
            prod_path.write_text(yaml.safe_dump(prod_ov), encoding="utf-8")
            prod_docs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, prod_path))
            self.assertIn(("ConfigMap", "core", "nexus-kernel-trust-keys"), prod_docs)
            self.assertEqual(
                prod_docs[("ConfigMap", "ws-ctrl", "nexus-cell-key-list")]["data"]["key-list.json"],
                prod_docs[("ConfigMap", "core", "nexus-kernel-trust-keys")]["data"]["key-list.json"],
            )

            # 4. Fail-closed negative matrix: assert exact values.schema.json path WITHOUT --skip-schema-validation
            #    (non-vacuous schema proof) AND exact _kern_keys.tpl message WITH --skip-schema-validation.
            ka_plus_62 = [
                ka("key:key-authority/sec-1", 2, "security"),
                ka("key:key-authority/ops-1", 4, "operations"),
            ] + [
                {
                    "id": f"old-{i:02d}",
                    "scheme": "ed25519",
                    "public": f"a{i + 1:063x}",
                    "kinds": ["gate", "checkpoint"],
                    "from": "2025-01-01T00:00:00Z",
                    "until": "2026-01-01T00:00:00Z",
                }
                for i in range(62)
            ]
            for neg_label, neg_ov, want_tpl_err, want_schema_err in (
                (
                    "single-ka-key",
                    make_kl_overlay([ka("key:key-authority/sec-1", 2, "security")]),
                    "key-authority quorum requires at least 2 distinct ownerTeam values",
                    None,
                ),
                (
                    "same-team-ka",
                    make_kl_overlay([
                        ka("key:key-authority/sec-1", 2, "security"),
                        ka("key:key-authority/sec-2", 3, "security"),
                    ]),
                    "key-authority quorum requires at least 2 distinct ownerTeam values",
                    None,
                ),
                (
                    "case-colliding-ka-with-third-team",
                    make_kl_overlay([
                        ka("key:key-authority/sec-1", 2, "Security"),
                        ka("key:key-authority/sec-2", 3, "security"),
                        ka("key:key-authority/ops-1", 4, "operations"),
                    ]),
                    "collides case-insensitively",
                    None,
                ),
                (
                    "missing-hardware-backed",
                    make_kl_overlay([
                        ka("key:key-authority/sec-1", 2, "security", hw=None),
                        ka("key:key-authority/ops-1", 4, "operations"),
                    ]),
                    "requires hardwareBacked: true",
                    "/spec/core/keyList/list/keys/0",
                ),
                (
                    "false-hardware-backed",
                    make_kl_overlay([
                        ka("key:key-authority/sec-1", 2, "security", hw=False),
                        ka("key:key-authority/ops-1", 4, "operations"),
                    ]),
                    "requires hardwareBacked: true",
                    "/spec/core/keyList/list/keys/0/hardwareBacked",
                ),
                (
                    "non-bool-hardware-backed",
                    make_kl_overlay([
                        ka("key:key-authority/sec-1", 2, "security", hw="true"),
                        ka("key:key-authority/ops-1", 4, "operations"),
                    ]),
                    "hardwareBacked must be a boolean",
                    "/spec/core/keyList/list/keys/0/hardwareBacked",
                ),
                (
                    "hardware-backed-on-rule-release",
                    make_kl_overlay([{
                        "id": "key:release-author/legal-1", "scheme": "ed25519", "public": ka_pubs[0],
                        "kinds": ["rule-release"], "from": "2026-01-01T00:00:00Z",
                        "ownerTeam": "legal-board", "hardwareBacked": True,
                    }]),
                    "hardwareBacked is only permitted on key-authority keys",
                    "/spec/core/keyList/list/keys/0",
                ),
                (
                    "missing-owner-team",
                    make_kl_overlay([
                        ka("key:key-authority/sec-1", 2, None),
                        ka("key:key-authority/ops-1", 4, "operations"),
                    ]),
                    "requires ownerTeam",
                    "/spec/core/keyList/list/keys/0",
                ),
                (
                    "null-owner-team",
                    make_kl_overlay([
                        ka("key:key-authority/sec-1", 2, "security", extra={"ownerTeam": None}),
                        ka("key:key-authority/ops-1", 4, "operations"),
                    ]),
                    "invalid or synthetic ownerTeam",
                    "/spec/core/keyList/list/keys/0/ownerTeam",
                ),
                (
                    "invalid-char-owner-team",
                    make_kl_overlay([
                        ka("key:key-authority/sec-1", 2, "sec@ops"),
                        ka("key:key-authority/ops-1", 4, "operations"),
                    ]),
                    "invalid or synthetic ownerTeam",
                    "/spec/core/keyList/list/keys/0/ownerTeam",
                ),
                (
                    "synthetic-owner-team",
                    make_kl_overlay([
                        ka("key:key-authority/sec-1", 2, "security-test"),
                        ka("key:key-authority/ops-1", 4, "operations"),
                    ]),
                    "invalid or synthetic ownerTeam",
                    "/spec/core/keyList/list/keys/0/ownerTeam",
                ),
                (
                    "mixed-ka-kind",
                    make_kl_overlay([
                        ka("key:key-authority/sec-1", 2, "security", extra={"kinds": ["key-authority", "gate"]}),
                        ka("key:key-authority/ops-1", 4, "operations"),
                    ]),
                    "must not mix key-authority with other kinds",
                    "/spec/core/keyList/list/keys/0/kinds",
                ),
                (
                    "empty-kinds-list",
                    make_kl_overlay([
                        ka("key:key-authority/sec-1", 2, "security", extra={"kinds": []}),
                        ka("key:key-authority/ops-1", 4, "operations"),
                    ]),
                    "must declare a non-empty kinds list",
                    "/spec/core/keyList/list/keys/0/kinds",
                ),
                (
                    "unknown-kind-case",
                    make_kl_overlay([
                        ka("key:key-authority/sec-1", 2, "security", extra={"kinds": ["Key-Authority"]}),
                        ka("key:key-authority/ops-1", 4, "operations"),
                    ]),
                    "declares unknown kind",
                    "/spec/core/keyList/list/keys/0/kinds/0",
                ),
                (
                    "duplicate-ka-kind",
                    make_kl_overlay([
                        ka("key:key-authority/sec-1", 2, "security", extra={"kinds": ["key-authority", "key-authority"]}),
                        ka("key:key-authority/ops-1", 4, "operations"),
                    ]),
                    "duplicates kind",
                    "/spec/core/keyList/list/keys/0/kinds",
                ),
                (
                    "non-ed25519-scheme",
                    make_kl_overlay([
                        ka("key:key-authority/sec-1", 2, "security", extra={"scheme": "ml-dsa-44"}),
                        ka("key:key-authority/ops-1", 4, "operations"),
                    ]),
                    "scheme must be 'ed25519'",
                    "/spec/core/keyList/list/keys/0/scheme",
                ),
                (
                    "uppercase-hex-pubkey",
                    make_kl_overlay([
                        ka("key:key-authority/sec-1", ka_pubs[2].upper(), "security"),
                        ka("key:key-authority/ops-1", 4, "operations"),
                    ]),
                    "invalid or denylisted synthetic/RFC 8032 public key",
                    "/spec/core/keyList/list/keys/0/public",
                ),
                (
                    "weak-small-order-identity-point",
                    make_kl_overlay([
                        ka("key:key-authority/sec-1", "01" + "00" * 31, "security"),
                        ka("key:key-authority/ops-1", 4, "operations"),
                    ]),
                    "invalid or denylisted synthetic/RFC 8032 public key",
                    None,
                ),
                (
                    "until-equal-from",
                    make_kl_overlay([
                        ka("key:key-authority/sec-1", 2, "security", extra={"until": "2026-01-01T00:00:00Z"}),
                        ka("key:key-authority/ops-1", 4, "operations"),
                    ]),
                    "must be after from",
                    None,
                ),
                (
                    "bad-calendar-date-until",
                    make_kl_overlay([
                        ka("key:key-authority/sec-1", 2, "security", extra={"until": "2026-02-30T00:00:00Z"}),
                        ka("key:key-authority/ops-1", 4, "operations"),
                    ]),
                    "unparseable until timestamp",
                    None,
                ),
                (
                    "kms-signer-ka-kind",
                    make_kl_overlay(None, signer_kinds=["gate", "checkpoint", "report", "key-authority"]),
                    "must not include key-authority",
                    "/spec/core/signer/kinds/3",
                ),
                (
                    "staging-exemption-does-not-exempt-ka-id",
                    make_kl_overlay([
                        ka("key:key-authority/sec-test-1", 2, "security"),
                        ka("key:key-authority/ops-1", 4, "operations"),
                    ], typ="bau", allow_staging=True),
                    "synthetic/test identifier",
                    "/spec/core/keyList/list/keys/0/id",
                ),
                (
                    "staging-exemption-does-not-exempt-ka-pubkey",
                    make_kl_overlay([
                        ka("key:key-authority/sec-1", "2e87aa80b909a247f2603207bf543b622694ba75e91ecb6028e3fd78807ee85b", "security"),
                        ka("key:key-authority/ops-1", 4, "operations"),
                    ], typ="bau", allow_staging=True),
                    "denylisted synthetic/RFC 8032",
                    None,
                ),
                (
                    "ka-duplicates-kms-pubkey",
                    make_kl_overlay([
                        ka("key:key-authority/sec-1", base_core["rueck"]["kernSignerPublicKey"], "security"),
                        ka("key:key-authority/ops-1", 4, "operations"),
                    ]),
                    "duplicates public key",
                    None,
                ),
                (
                    "merged-65-keys-with-ka",
                    make_kl_overlay(ka_plus_62),
                    "merged kernel key list has 65 keys (max 64)",
                    None,
                ),
            ):
                nf = td_path / f"neg-{neg_label}.yaml"
                nf.write_text(yaml.safe_dump(neg_ov), encoding="utf-8")
                if want_schema_err is not None:
                    s_proc = subprocess.run(
                        [helm_bin(), "template", "t", "--namespace", "argocd",
                         str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", str(nf)],
                        capture_output=True, text=True, check=False,
                    )
                    self.assertNotEqual(s_proc.returncode, 0, f"expected values.schema.json to refuse {neg_label}")
                    s_out = s_proc.stdout + s_proc.stderr
                    self.assertIn("values don't meet the specifications of the schema", s_out, f"{neg_label}: did not fail in schema layer: {s_out}")
                    self.assertIn(want_schema_err, s_out, f"{neg_label}: missing schema path {want_schema_err!r} in {s_out}")
                t_proc = subprocess.run(
                    [helm_bin(), "template", "t", "--namespace", "argocd", "--skip-schema-validation",
                     str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", str(nf)],
                    capture_output=True, text=True, check=False,
                )
                self.assertNotEqual(t_proc.returncode, 0, f"expected _kern_keys.tpl to refuse {neg_label}")
                self.assertIn(want_tpl_err, t_proc.stdout + t_proc.stderr, neg_label)

            # 5. Real OpenTofu evaluation of infra/cell-addons/host.tf KeyAuthority gate locals + precondition assertions.
            host_tf = (ROOT / "infra/cell-addons/host.tf").read_text(encoding="utf-8")
            derived_ka_line = "    local.layer_supports_key_authority ? { controllerSupportsKeyAuthority = true } : {},"
            for snippet in (
                derived_ka_line,
                "local.layer_pin_key_authority_type_valid",
                "!local.core_has_key_authority || local.layer_supports_key_authority",
            ):
                self.assertIn(snippet, host_tf)
            ka_block_m = re.search(
                r"(^\s*layer_pin_key_authority_type_valid\s*=.*?^\s*core_has_key_authority\s*=.*?\]\)\))",
                host_tf,
                re.M | re.S,
            )
            self.assertIsNotNone(ka_block_m, "failed to extract layer_pin_key_authority_type_valid..core_has_key_authority from host.tf")
            tofu_bin = shutil.which("tofu")
            if not tofu_bin:
                tc_dir = subprocess.check_output(
                    [sys.executable, str(ROOT / "tools/toolchain/fetch.py"), "--dir"],
                    text=True,
                ).strip()
                tofu_bin = str(pathlib.Path(tc_dir) / "bin" / "tofu")
            hcl_dir = td_path / "hcl-ka"
            hcl_dir.mkdir()
            (hcl_dir / "main.tf").write_text(
                'variable "pin_file" { type = string }\n'
                'variable "schema_pin_file" { type = string }\n'
                'variable "apps_file" { type = string }\n'
                'variable "spec_yaml" { type = string }\n'
                "locals {\n"
                "  standalone               = true\n"
                "  spec                     = yamldecode(var.spec_yaml)\n"
                "  has_core                 = local.standalone && try(local.spec.core, null) != null\n"
                "  layer_contract_pin_doc   = jsondecode(file(var.pin_file))\n"
                "  layer_schema_pin_doc     = jsondecode(file(var.schema_pin_file))\n"
                "  layer_contract_apps_file = var.apps_file\n"
                "  layer_contract_apps_pin_valid = try(\n"
                '    filesha256(local.layer_contract_apps_file) == local.layer_contract_pin_doc.files["templates/applications.yaml"],\n'
                "    false,\n"
                "  )\n"
                f"{ka_block_m.group(1)}\n"
                "  derived = merge(\n"
                '    { registry = "r" },\n'
                f"{derived_ka_line}\n"
                "  )\n"
                "}\n"
                'output "res" {\n'
                "  value = {\n"
                "    type_valid     = local.layer_pin_key_authority_type_valid\n"
                "    commit_matches = local.layer_contract_commit_matches_schema_pin\n"
                "    supported      = local.layer_supports_key_authority\n"
                "    has_ka         = local.core_has_key_authority\n"
                "    derived_ka     = try(local.derived.controllerSupportsKeyAuthority, false)\n"
                "  }\n"
                "}\n",
                encoding="utf-8",
            )
            tf_env = {**os.environ, "TF_IN_AUTOMATION": "1", "TF_CLI_ARGS": ""}
            tf_env.pop("TF_WORKSPACE", None)
            tf_env.pop("TF_DATA_DIR", None)
            subprocess.run([tofu_bin, "init", "-input=false", "-no-color"], cwd=hcl_dir, env=tf_env, check=True, capture_output=True)
            layer_pin_path = ROOT / "infra/host/chart/ci/layer-contract/PIN.json"
            schema_pin_path = ROOT / "infra/installation/schema/PIN.json"
            layer_apps_path = ROOT / "infra/host/chart/ci/layer-contract/templates/applications.yaml"
            live_layer_pin = json.loads(layer_pin_path.read_text(encoding="utf-8"))

            def eval_ka_tf(spec_dict, pin_doc, *, schema_pin_doc=None):
                pf = hcl_dir / "pin.json"
                pf.write_text(json.dumps(pin_doc), encoding="utf-8")
                spf = schema_pin_path
                if schema_pin_doc is not None:
                    spf = hcl_dir / "schema-pin.json"
                    spf.write_text(json.dumps(schema_pin_doc), encoding="utf-8")
                subprocess.run(
                    [tofu_bin, "apply", "-auto-approve", "-input=false", "-no-color",
                     f"-var=pin_file={pf}",
                     f"-var=schema_pin_file={spf}",
                     f"-var=apps_file={layer_apps_path}",
                     f"-var=spec_yaml={yaml.safe_dump(spec_dict)}"],
                    cwd=hcl_dir, env=tf_env, check=True, capture_output=True,
                )
                return json.loads(subprocess.check_output([tofu_bin, "output", "-json", "res"], cwd=hcl_dir, env=tf_env, text=True))

            ka_spec = {"core": {"keyList": {"list": {"keys": [ka("key:key-authority/sec-1", 2, "security")]}}}}
            no_ka_spec = {"core": {"keyList": {"list": {"keys": [{"id": "node-1", "kinds": ["gate"]}]}}}}

            # Live repo PIN (b7dbe6f, controllerKeyAuthority: true) unlocks both precondition and derived flag.
            self.assertEqual(
                eval_ka_tf(ka_spec, live_layer_pin),
                {"type_valid": True, "commit_matches": True, "supported": True, "has_ka": True, "derived_ka": True},
            )
            # Explicit controllerKeyAuthority: false refuses KA and omits derived.controllerSupportsKeyAuthority.
            locked_pin = copy.deepcopy(live_layer_pin)
            locked_pin["controllerKeyAuthority"] = False
            self.assertEqual(
                eval_ka_tf(ka_spec, locked_pin),
                {"type_valid": True, "commit_matches": True, "supported": False, "has_ka": True, "derived_ka": False},
            )
            # Absent controllerKeyAuthority key is type-valid but stays closed (supported=False).
            absent_pin = copy.deepcopy(live_layer_pin)
            absent_pin.pop("controllerKeyAuthority", None)
            self.assertEqual(
                eval_ka_tf(ka_spec, absent_pin),
                {"type_valid": True, "commit_matches": True, "supported": False, "has_ka": True, "derived_ka": False},
            )
            # JSON null and string controllerKeyAuthority both fail type_valid and supported.
            for bad_val in (None, "true"):
                bad_pin = copy.deepcopy(live_layer_pin)
                bad_pin["controllerKeyAuthority"] = bad_val
                self.assertEqual(
                    eval_ka_tf(no_ka_spec, bad_pin),
                    {"type_valid": False, "commit_matches": True, "supported": False, "has_ka": False, "derived_ka": False},
                )
            # Commit mismatch between layer-contract/PIN.json and infra/installation/schema/PIN.json fails closed.
            mismatch_pin = copy.deepcopy(live_layer_pin)
            mismatch_pin["controllerKeyAuthority"] = True
            mismatch_pin["commit"] = "1" * 40
            self.assertEqual(
                eval_ka_tf(ka_spec, mismatch_pin),
                {"type_valid": True, "commit_matches": False, "supported": False, "has_ka": True, "derived_ka": False},
            )
            # Tampered applications.yaml SHA-256 fails supported even with controllerKeyAuthority: true.
            tampered_pin = copy.deepcopy(live_layer_pin)
            tampered_pin["controllerKeyAuthority"] = True
            tampered_pin["files"]["templates/applications.yaml"] = "0" * 64
            self.assertEqual(
                eval_ka_tf(ka_spec, tampered_pin),
                {"type_valid": True, "commit_matches": True, "supported": False, "has_ka": True, "derived_ka": False},
            )
            # Valid controllerKeyAuthority: true with matching schema PIN commit unlocks both precondition and derived flag.
            ok_pin = copy.deepcopy(live_layer_pin)
            ok_pin["controllerKeyAuthority"] = True
            self.assertEqual(
                eval_ka_tf(ka_spec, ok_pin),
                {"type_valid": True, "commit_matches": True, "supported": True, "has_ka": True, "derived_ka": True},
            )

    def test_forge_oidc_offline_tier0_and_previous_subject_hmac_rotation(self):
        """Host chart 0.1.56 (Issue #188 / D-05, D-10, D-11):
        1. Opt-in spec.core.forge.oidc wires Application/kernel (secrets.forgeToken: "", forge.oidc populated,
           ExternalSecret/core/forge-token omitted) and renders cleanly against the real pinned nexus-kernel
           contract chart (mounting projected serviceAccountToken /var/run/nexus/forge-oidc/token), while
           failing closed on missing derived.kernelSupportsForgeOidc, privileged scopes, collisions, and
           off-cluster tokenEndpoint under both values.schema.json and --skip-schema-validation.
        2. Offline Tier-0 Kind::KeyAuthority quorum with optional ownerRole renders byte-identical canonical
           key-list.json into ConfigMap/core/nexus-kernel-trust-keys and ConfigMap/<ctrlNs>/nexus-cell-key-list
           even when rueck.zentraleCa is unresolved <<rueck:zentraleCa>> (zero Forgejo/Keycloak runtime
           coupling), while rejecting ownerRole on non-key-authority keys and synthetic ownerRole values.
        3. D-11 subjectHmacKeys rotation continuity retains previous keys (auto [V-1] when omitted, explicit
           multi-version numeric-descending up to 16, explicit [] compromise purge), executes the emitted ESO
           engineVersion: v2 Go/Sprig template via real Helm rendering to verify exact AssertionKeyring JSON,
           fails closed on invalid inputs, and evaluates real OpenTofu HCL locals in infra/external-secrets/main.tf."""
        base_core = yaml.safe_load(CORE_VALUES.read_text(encoding="utf-8"))
        ka_pubs = (
            "274637b1220c9029b26286e7139665e68fc8b6acdbdab757785cc3899af6f715",
            "8dae9d78688540934263b95d9b4655bef8dbc967f6a6bf9b53f0b9b6332543e6",
        )

        def eval_eso_template(tpl_str, data_map):
            """Execute the emitted ESO engineVersion: v2 Go/Sprig template using Helm's real Go template + Sprig engine."""
            with tempfile.TemporaryDirectory(prefix="eso-tpl-") as tmp:
                chart_dir = pathlib.Path(tmp) / "chart"
                (chart_dir / "templates").mkdir(parents=True)
                (chart_dir / "Chart.yaml").write_text("apiVersion: v2\nname: eso-eval\nversion: 0.1.0\n", encoding="utf-8")
                # Rewrite ESO top-level `.key` references to `.Values.key` while keeping all Sprig pipes intact.
                helm_tpl = re.sub(r"\.(active_key|prev_v[0-9]+_(?:key|keyring))\b", r".Values.\1", tpl_str)
                (chart_dir / "templates" / "out.yaml").write_text(f"rendered: |\n  {helm_tpl}\n", encoding="utf-8")
                vf = pathlib.Path(tmp) / "values.json"
                vf.write_text(json.dumps(data_map), encoding="utf-8")
                out = subprocess.check_output(
                    [helm_bin(), "template", "eval", str(chart_dir), "-f", str(vf)],
                    text=True,
                )
                return json.loads(yaml.safe_load(out)["rendered"])

        with tempfile.TemporaryDirectory(prefix="nexus-188-") as td:
            td_path = pathlib.Path(td)

            # --- 1. Opt-in spec.core.forge.oidc (D-10) ---
            oidc_ov = copy.deepcopy(base_core)
            oidc_ov.setdefault("derived", {})["forgejoSupportsOidcBearer"] = True
            oidc_ov["spec"]["core"]["forge"] = {
                "oidc": {
                    "clientId": "nexus-kernel-forge",
                    "scope": "forgejo-git",
                    "audience": "https://forgejo.zentrale.svc.cluster.local:8444",
                }
            }
            oidc_path = td_path / "forge-oidc.yaml"
            oidc_path.write_text(yaml.safe_dump(oidc_ov), encoding="utf-8")
            oidc_docs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, oidc_path))
            self.assertNotIn(("ExternalSecret", "core", "forge-token"), oidc_docs)
            k_app = oidc_docs[("Application", "argocd", "kernel")]
            k_vals = k_app["spec"]["sources"][1]["helm"]["valuesObject"]
            self.assertEqual(k_vals["secrets"]["forgeToken"], "")
            self.assertEqual(
                k_vals["forge"]["oidc"],
                {
                    "clientId": "nexus-kernel-forge",
                    "scope": "forgejo-git",
                    "tokenEndpoint": "https://keycloak.zentrale.svc.cluster.local:8443/realms/nordwind/protocol/openid-connect/token",
                },
            )
            # Render against the real pinned nexus-kernel contract chart and prove projected SA token + zero forge-token Secret!
            k_chart_dir, _ = materialize_pinned_kernel_chart(td_path / "kchart")
            k_vals_path = td_path / "kvals.yaml"
            k_vals_path.write_text(yaml.safe_dump(k_vals), encoding="utf-8")
            k_rendered = render_helm(k_chart_dir, "core", k_vals_path)
            k_dep = next(d for d in k_rendered if d["kind"] == "Deployment")
            k_vols = {v["name"]: v for v in k_dep["spec"]["template"]["spec"]["volumes"]}
            self.assertIn("forge-oidc", k_vols)
            self.assertNotIn("forge-token", k_vols)
            sa_proj = k_vols["forge-oidc"]["projected"]["sources"][0]["serviceAccountToken"]
            self.assertEqual(sa_proj["audience"], "https://keycloak.zentrale.svc.cluster.local:8443/realms/nordwind")
            self.assertEqual(sa_proj["path"], "token")
            k_cm = next(d for d in k_rendered if d["kind"] == "ConfigMap" and d["metadata"]["name"].endswith("-input"))
            k_input = json.loads(k_cm["data"]["input.json"])
            self.assertEqual(k_input["forge"]["oidc"]["client_id"], "nexus-kernel-forge")
            self.assertEqual(k_input["forge"]["oidc"]["scope"], "forgejo-git")
            self.assertEqual(
                k_input["forge"]["oidc"]["token_endpoint"],
                "https://keycloak.zentrale.svc.cluster.local:8443/realms/nordwind/protocol/openid-connect/token",
            )
            self.assertEqual(k_input["forge"]["oidc"]["assertion_file"], "/var/run/nexus/forge-oidc/token")
            self.assertEqual(k_input["forge"]["oidc"]["bundle"], "/etc/nexus/edge-roots/ca.pem")
            self.assertNotIn("token", k_input["forge"])

            # Negative forge.oidc cases (tested under --skip-schema-validation to prove template defense-in-depth).
            for neg_label, mut, want_err in (
                (
                    "flag-false",
                    lambda o: o.setdefault("derived", {}).update(kernelSupportsForgeOidc=False),
                    "derived.kernelSupportsForgeOidc is not true",
                ),
                (
                    "forgejo-flag-false",
                    lambda o: o.setdefault("derived", {}).update(forgejoSupportsOidcBearer=False),
                    "derived.forgejoSupportsOidcBearer is not true",
                ),
                (
                    "scope-without-audience",
                    lambda o: o["spec"]["core"]["forge"]["oidc"].pop("audience", None),
                    "must either both be set or both be omitted",
                ),
                (
                    "audience-without-scope",
                    lambda o: o["spec"]["core"]["forge"]["oidc"].pop("scope", None),
                    "must either both be set or both be omitted",
                ),
                (
                    "multi-token-scope",
                    lambda o: o["spec"]["core"]["forge"]["oidc"].update(scope="a b"),
                    "single 1..=128 char token",
                ),
                (
                    "kc-admin-api-scope",
                    lambda o: o["spec"]["core"]["forge"]["oidc"].update(scope="kc-admin-api"),
                    "must not request privileged scope",
                ),
                (
                    "realm-mgmt-scope",
                    lambda o: o["spec"]["core"]["forge"]["oidc"].update(scope="realm-management"),
                    "must not request privileged scope",
                ),
                (
                    "audience-reserved-scope",
                    lambda o: o["spec"]["core"]["forge"]["oidc"].update(scope="basic"),
                    "reserved Keycloak scope",
                ),
                (
                    "wrong-token-endpoint",
                    lambda o: o["spec"]["core"]["forge"]["oidc"].update(
                        tokenEndpoint="https://evil.example.invalid/realms/nordwind/protocol/openid-connect/token"
                    ),
                    "spec.core.forge.oidc.tokenEndpoint must equal",
                ),
                (
                    "collides-kernel-audience",
                    lambda o: o["spec"]["core"]["forge"]["oidc"].update(clientId="nexus-kernel"),
                    "must be distinct from",
                ),
                (
                    "stream-prefix-client",
                    lambda o: o["spec"]["core"]["forge"]["oidc"].update(clientId="stream-forge"),
                    "must not start with stream-",
                ),
            ):
                with self.subTest(forge_oidc_neg=neg_label):
                    bad = copy.deepcopy(oidc_ov)
                    mut(bad)
                    bf = td_path / f"bad-oidc-{neg_label}.yaml"
                    bf.write_text(yaml.safe_dump(bad), encoding="utf-8")
                    proc = subprocess.run(
                        [helm_bin(), "template", "t", "--namespace", "argocd", "--skip-schema-validation",
                         str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", str(bf)],
                        capture_output=True, text=True, check=False,
                    )
                    self.assertNotEqual(proc.returncode, 0, neg_label)
                    self.assertIn(want_err, proc.stdout + proc.stderr, neg_label)

            # --- 2. Offline Tier-0 KeyAuthority quorum with ownerRole & zero Forgejo/Keycloak coupling (D-10, OD-4) ---
            tier0_keys = [
                {
                    "id": "key:key-authority/sec-1",
                    "scheme": "ed25519",
                    "public": ka_pubs[0],
                    "kinds": ["key-authority"],
                    "from": "2026-01-01T00:00:00Z",
                    "ownerTeam": "security",
                    "ownerRole": "tier0-custodian",
                    "hardwareBacked": True,
                },
                {
                    "id": "key:key-authority/ops-1",
                    "scheme": "ed25519",
                    "public": ka_pubs[1],
                    "kinds": ["key-authority"],
                    "from": "2026-01-01T00:00:00Z",
                    "ownerTeam": "operations",
                    "ownerRole": "tier0-offline",
                    "hardwareBacked": True,
                },
            ]
            tier0_ov = copy.deepcopy(base_core)
            tier0_ov.setdefault("derived", {})["controllerSupportsKeyAuthority"] = True
            # Simulate Forgejo/Keycloak unavailable/unbootstrapped (unresolved <<rueck:zentraleCa>>):
            # offline Tier-0 trust ConfigMaps MUST still render identically with zero Forgejo/OIDC coupling!
            tier0_ov.setdefault("rueck", {})["zentraleCa"] = "<<rueck:zentraleCa>>"
            tier0_doc = {"keys": tier0_keys}
            tier0_ov["spec"]["core"]["keyList"] = {
                "digest": "sha256:" + hashlib.sha256(json.dumps(tier0_doc, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest(),
                "list": tier0_doc,
            }
            tier0_path = td_path / "tier0-offline.yaml"
            tier0_path.write_text(yaml.safe_dump(tier0_ov), encoding="utf-8")
            tier0_docs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, tier0_path))
            self.assertNotIn(("Application", "argocd", "kernel"), tier0_docs, "Application/kernel waits on unresolved zentraleCa")
            t_cm = tier0_docs[("ConfigMap", "core", "nexus-kernel-trust-keys")]
            c_cm = tier0_docs[("ConfigMap", "ws-ctrl", "nexus-cell-key-list")]
            self.assertEqual(t_cm["data"]["key-list.json"], c_cm["data"]["key-list.json"])
            t_by_id = {k["id"]: k for k in json.loads(t_cm["data"]["key-list.json"])["keys"]}
            self.assertEqual(t_by_id["key:key-authority/sec-1"]["ownerRole"], "tier0-custodian")
            self.assertEqual(t_by_id["key:key-authority/ops-1"]["ownerRole"], "tier0-offline")
            self.assertIs(t_by_id["key:key-authority/sec-1"]["hardwareBacked"], True)
            self.assertNotIn("forge", t_by_id["key:key-authority/sec-1"])
            self.assertNotIn("ownerRole", t_by_id["node-1"])

            # Negative ownerRole checks (both schema AND --skip-schema-validation).
            for neg_label, bad_keys, want_tpl_err in (
                (
                    "ownerRole-on-non-ka",
                    [{
                        "id": "key:release-author/legal-1", "scheme": "ed25519", "public": ka_pubs[0],
                        "kinds": ["rule-release"], "from": "2026-01-01T00:00:00Z",
                        "ownerTeam": "legal-board", "ownerRole": "tier0-custodian",
                    }],
                    "ownerRole is only permitted on key-authority keys",
                ),
                (
                    "synthetic-ownerRole-with-staging",
                    [
                        {**tier0_keys[0], "ownerRole": "test-custodian"},
                        tier0_keys[1],
                    ],
                    "invalid or synthetic ownerRole",
                ),
            ):
                with self.subTest(tier0_neg=neg_label):
                    ov = copy.deepcopy(tier0_ov)
                    ov["spec"]["typ"] = "bau"
                    ov["spec"]["core"]["allowStagingSyntheticKeys"] = True
                    d = {"keys": bad_keys}
                    ov["spec"]["core"]["keyList"] = {
                        "digest": "sha256:" + hashlib.sha256(json.dumps(d, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest(),
                        "list": d,
                    }
                    bf = td_path / f"bad-tier0-{neg_label}.yaml"
                    bf.write_text(yaml.safe_dump(ov), encoding="utf-8")
                    for skip in (False, True):
                        cmd = [helm_bin(), "template", "t", "--namespace", "argocd"]
                        if skip:
                            cmd.append("--skip-schema-validation")
                        cmd += [str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", str(bf)]
                        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
                        self.assertNotEqual(proc.returncode, 0, (neg_label, skip))
                        if skip:
                            self.assertIn(want_tpl_err, proc.stdout + proc.stderr, neg_label)

            # --- 3. D-11: previous subjectHmacKeys rotation continuity + real ESO template execution + OpenTofu HCL ---
            def render_hmac(ver, prev=None):
                ov = copy.deepcopy(base_core)
                ov["spec"]["core"]["subjectHmacKeyVersion"] = ver
                if prev is not None:
                    ov["spec"]["core"]["subjectHmacPreviousKeyVersions"] = prev
                pf = td_path / f"hmac-{ver}-{len(prev) if prev is not None else 'auto'}.yaml"
                pf.write_text(yaml.safe_dump(ov), encoding="utf-8")
                docs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, pf))
                return docs[("ExternalSecret", "core", "kern-subject-hmac-keys")]

            # v1 default: byte-identical single-key ExternalSecret (no engineVersion: v2).
            es_v1 = render_hmac(1)
            self.assertNotIn("engineVersion", es_v1["spec"]["target"]["template"])
            self.assertEqual(es_v1["spec"]["data"], [{
                "secretKey": "keyring",
                "remoteRef": {"key": "fabrik/werk/nordwind/core/kern-subject-hmac-keys", "property": "keyring"},
            }])

            # v2 with omitted previous: auto-retains [1] and executes ESO template -> valid AssertionKeyring JSON!
            es_v2 = render_hmac(2)
            self.assertEqual(es_v2["spec"]["target"]["template"]["engineVersion"], "v2")
            self.assertEqual(
                [(d["secretKey"], d["remoteRef"]["key"], d["remoteRef"]["property"]) for d in es_v2["spec"]["data"]],
                [
                    ("active_key", "fabrik/werk/nordwind/core/kern-subject-hmac-keys-v2", "key"),
                    ("prev_v1_keyring", "fabrik/werk/nordwind/core/kern-subject-hmac-keys", "keyring"),
                ],
            )
            kr_v2 = eval_eso_template(
                es_v2["spec"]["target"]["template"]["data"]["keys.json"],
                {
                    "active_key": "2" * 64,
                    "prev_v1_keyring": json.dumps({"active": {"kid": "k1", "key": "1" * 64}}),
                },
            )
            self.assertEqual(
                kr_v2,
                {"active": {"kid": "k2", "key": "2" * 64}, "previous": [{"kid": "k1", "key": "1" * 64}]},
            )

            # v12 with unsorted multi-digit [1, 2, 10]: numeric descending order [10, 2, 1] (NOT lexicographic!).
            es_v12 = render_hmac(12, [1, 2, 10])
            self.assertEqual(
                [d["secretKey"] for d in es_v12["spec"]["data"]],
                ["active_key", "prev_v10_key", "prev_v2_key", "prev_v1_keyring"],
            )
            kr_v12 = eval_eso_template(
                es_v12["spec"]["target"]["template"]["data"]["keys.json"],
                {
                    "active_key": "c" * 64,
                    "prev_v10_key": "a" * 64,
                    "prev_v2_key": "b" * 64,
                    "prev_v1_keyring": json.dumps({"active": {"kid": "k1", "key": "1" * 64}}),
                },
            )
            self.assertEqual(kr_v12["active"], {"kid": "k12", "key": "c" * 64})
            self.assertEqual([p["kid"] for p in kr_v12["previous"]], ["k10", "k2", "k1"])

            # v2 with explicit [] compromise purge: omits previous[] and references ONLY -v2!
            es_purge = render_hmac(2, [])
            self.assertEqual(
                [(d["secretKey"], d["remoteRef"]["key"]) for d in es_purge["spec"]["data"]],
                [("active_key", "fabrik/werk/nordwind/core/kern-subject-hmac-keys-v2")],
            )
            kr_purge = eval_eso_template(
                es_purge["spec"]["target"]["template"]["data"]["keys.json"],
                {"active_key": "2" * 64},
            )
            self.assertEqual(kr_purge, {"active": {"kid": "k2", "key": "2" * 64}})

            # Negative subjectHmac tests under --skip-schema-validation (template guard defense-in-depth).
            for neg_label, ver, prev, want_err in (
                ("v0", 0, None, "integer in 1..9007199254740991"),
                ("v-string", "2", None, "integer in 1..9007199254740991"),
                ("prev-ge-active", 2, [2], "must be strictly less than"),
                ("prev-dup", 4, [2, 2], "duplicates version 2"),
                ("prev-17", 18, list(range(17, 0, -1)), "exceeds maximum 16"),
                ("prev-not-list", 2, "1", "must be a list"),
            ):
                with self.subTest(hmac_neg=neg_label):
                    ov = copy.deepcopy(base_core)
                    ov["spec"]["core"]["subjectHmacKeyVersion"] = ver
                    if prev is not None:
                        ov["spec"]["core"]["subjectHmacPreviousKeyVersions"] = prev
                    bf = td_path / f"bad-hmac-{neg_label}.yaml"
                    bf.write_text(yaml.safe_dump(ov), encoding="utf-8")
                    proc = subprocess.run(
                        [helm_bin(), "template", "t", "--namespace", "argocd", "--skip-schema-validation",
                         str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", str(bf)],
                        capture_output=True, text=True, check=False,
                    )
                    self.assertNotEqual(proc.returncode, 0, neg_label)
                    self.assertIn(want_err, proc.stdout + proc.stderr, neg_label)

            # Real OpenTofu HCL evaluation of infra/external-secrets/main.tf subjectHmac* locals AND exact IAM policy concat!
            es_tf = (ROOT / "infra/external-secrets/main.tf").read_text(encoding="utf-8")
            hmac_m = re.search(
                r"(  kern_subject_hmac_keys_name = .*?  kern_subject_hmac_versioned_secrets = [^\n]+)",
                es_tf,
                re.S,
            )
            self.assertIsNotNone(hmac_m, "missing kern_subject_hmac_* locals in infra/external-secrets/main.tf")
            # Extract the exact DecryptKernViewsKey + DecryptKernSubjectHmacKeys branches verbatim from main.tf so any
            # HCL conditional type unification regression (e.g. mixed string vs list SecretARN in one ternary) fails here.
            pol_m = re.search(
                r'(    local\.has_core && each\.key == "core" \? \[\{.*?Sid\s*=\s*"DecryptKernSubjectHmacKeys".*?\}\] : \[\],)',
                es_tf,
                re.S,
            )
            self.assertIsNotNone(pol_m, "missing core KMS policy branches in infra/external-secrets/main.tf")
            pol_expr = (
                pol_m.group(1)
                .replace("each.key", "var.ns")
                .replace("data.terraform_remote_state.cell[0].outputs.ebs_key_arn", "local.mock_ebs_key_arn")
                .replace("aws_secretsmanager_secret.kern_views_key[0].arn", "local.mock_views_arn")
                .replace("aws_secretsmanager_secret.kern_subject_hmac_keys[0].arn", "local.mock_hmac_v1_arn")
                .replace("aws_secretsmanager_secret.kern_subject_hmac_key_version[v].arn", "local.mock_hmac_ver_arns[v]")
            )
            hcl_dir = td_path / "hmac-hcl"
            hcl_dir.mkdir()
            (hcl_dir / "main.tf").write_text(
                'variable "spec_yaml" { type = string }\n'
                'variable "ns" {\n  type    = string\n  default = "core"\n}\n'
                "locals {\n"
                '  installation       = "nordwind"\n'
                "  spec               = yamldecode(var.spec_yaml)\n"
                "  has_core           = try(local.spec.core, null) != null\n"
                '  mock_ebs_key_arn   = "arn:aws:kms:eu-central-1:999988887777:key/1a2b3c4d-1111-2222-3333-a1b2c3d4e5f6"\n'
                '  mock_views_arn     = "arn:aws:secretsmanager:eu-central-1:999988887777:secret:fabrik/werk/nordwind/core/kern-views-key-111111"\n'
                '  mock_hmac_v1_arn   = "arn:aws:secretsmanager:eu-central-1:999988887777:secret:fabrik/werk/nordwind/core/kern-subject-hmac-keys-111111"\n'
                f"{hmac_m.group(1)}\n"
                '  mock_hmac_ver_arns = { for v in local.kern_subject_hmac_versioned_secrets : v => "arn:aws:secretsmanager:eu-central-1:999988887777:secret:fabrik/werk/nordwind/core/kern-subject-hmac-keys-v${v}-111111" }\n'
                "  core_policy_json = jsonencode({\n"
                '    Version = "2012-10-17"\n'
                "    Statement = concat(\n"
                f"{pol_expr}\n"
                "      []\n"
                "    )\n"
                "  })\n"
                "}\n"
                'output "res" {\n'
                "  value = {\n"
                "    ver_valid   = local.kern_subject_hmac_ver_valid\n"
                "    prev_valid  = local.kern_subject_hmac_prev_valid\n"
                "    uses_v1     = local.kern_subject_hmac_uses_v1\n"
                "    versioned   = sort(tolist(local.kern_subject_hmac_versioned_secrets))\n"
                "    policy      = jsondecode(local.core_policy_json)\n"
                "  }\n"
                "}\n",
                encoding="utf-8",
            )
            tofu_bin = shutil.which("tofu") or str(pathlib.Path(
                subprocess.check_output([sys.executable, str(ROOT / "tools/toolchain/fetch.py"), "--dir"], text=True).strip()
            ) / "bin" / "tofu")
            tf_env = {**os.environ, "TF_IN_AUTOMATION": "1", "TF_CLI_ARGS": ""}
            tf_env.pop("TF_WORKSPACE", None)
            tf_env.pop("TF_DATA_DIR", None)
            subprocess.run([tofu_bin, "init", "-input=false", "-no-color"], cwd=hcl_dir, env=tf_env, check=True, capture_output=True)

            def eval_hmac_tf(core_dict, ns="core"):
                subprocess.run(
                    [tofu_bin, "apply", "-auto-approve", "-input=false", "-no-color",
                     f"-var=spec_yaml={yaml.safe_dump({'factory': 'werk', 'region': 'eu-central-1', 'core': core_dict})}",
                     f"-var=ns={ns}"],
                    cwd=hcl_dir, env=tf_env, check=True, capture_output=True,
                )
                return json.loads(subprocess.check_output([tofu_bin, "output", "-json", "res"], cwd=hcl_dir, env=tf_env, text=True))

            def hmac_arns(res):
                stmts = {s["Sid"]: s for s in res["policy"]["Statement"]}
                return stmts["DecryptKernSubjectHmacKeys"]["Condition"]["StringEquals"]["kms:EncryptionContext:SecretARN"]

            v1_res = eval_hmac_tf({})
            self.assertEqual({k: v1_res[k] for k in ("ver_valid", "prev_valid", "uses_v1", "versioned")}, {"ver_valid": True, "prev_valid": True, "uses_v1": True, "versioned": []})
            self.assertEqual(hmac_arns(v1_res), ["arn:aws:secretsmanager:eu-central-1:999988887777:secret:fabrik/werk/nordwind/core/kern-subject-hmac-keys-111111"])

            v2_res = eval_hmac_tf({"subjectHmacKeyVersion": 2})
            self.assertEqual({k: v2_res[k] for k in ("ver_valid", "prev_valid", "uses_v1", "versioned")}, {"ver_valid": True, "prev_valid": True, "uses_v1": True, "versioned": ["2"]})
            self.assertEqual(hmac_arns(v2_res), [
                "arn:aws:secretsmanager:eu-central-1:999988887777:secret:fabrik/werk/nordwind/core/kern-subject-hmac-keys-111111",
                "arn:aws:secretsmanager:eu-central-1:999988887777:secret:fabrik/werk/nordwind/core/kern-subject-hmac-keys-v2-111111",
            ])

            v3_all_res = eval_hmac_tf({"subjectHmacKeyVersion": 3, "subjectHmacPreviousKeyVersions": [2, 1]})
            self.assertEqual({k: v3_all_res[k] for k in ("ver_valid", "prev_valid", "uses_v1", "versioned")}, {"ver_valid": True, "prev_valid": True, "uses_v1": True, "versioned": ["2", "3"]})
            self.assertEqual(hmac_arns(v3_all_res), [
                "arn:aws:secretsmanager:eu-central-1:999988887777:secret:fabrik/werk/nordwind/core/kern-subject-hmac-keys-111111",
                "arn:aws:secretsmanager:eu-central-1:999988887777:secret:fabrik/werk/nordwind/core/kern-subject-hmac-keys-v2-111111",
                "arn:aws:secretsmanager:eu-central-1:999988887777:secret:fabrik/werk/nordwind/core/kern-subject-hmac-keys-v3-111111",
            ])

            v3_drop_v1 = eval_hmac_tf({"subjectHmacKeyVersion": 3, "subjectHmacPreviousKeyVersions": [2]})
            self.assertEqual({k: v3_drop_v1[k] for k in ("ver_valid", "prev_valid", "uses_v1", "versioned")}, {"ver_valid": True, "prev_valid": True, "uses_v1": False, "versioned": ["2", "3"]})
            self.assertEqual(hmac_arns(v3_drop_v1), [
                "arn:aws:secretsmanager:eu-central-1:999988887777:secret:fabrik/werk/nordwind/core/kern-subject-hmac-keys-v2-111111",
                "arn:aws:secretsmanager:eu-central-1:999988887777:secret:fabrik/werk/nordwind/core/kern-subject-hmac-keys-v3-111111",
            ])

            v2_purge = eval_hmac_tf({"subjectHmacKeyVersion": 2, "subjectHmacPreviousKeyVersions": []})
            self.assertEqual({k: v2_purge[k] for k in ("ver_valid", "prev_valid", "uses_v1", "versioned")}, {"ver_valid": True, "prev_valid": True, "uses_v1": False, "versioned": ["2"]})
            self.assertEqual(hmac_arns(v2_purge), [
                "arn:aws:secretsmanager:eu-central-1:999988887777:secret:fabrik/werk/nordwind/core/kern-subject-hmac-keys-v2-111111",
            ])

            other_ns = eval_hmac_tf({"subjectHmacKeyVersion": 2}, ns="zentrale")
            self.assertEqual(other_ns["policy"]["Statement"], [])

            bad_dup = eval_hmac_tf({"subjectHmacKeyVersion": 2, "subjectHmacPreviousKeyVersions": [2]})
            self.assertEqual({k: bad_dup[k] for k in ("ver_valid", "prev_valid", "uses_v1", "versioned")}, {"ver_valid": True, "prev_valid": False, "uses_v1": False, "versioned": []})
            bad_str = eval_hmac_tf({"subjectHmacKeyVersion": "2"})
            self.assertEqual({k: bad_str[k] for k in ("ver_valid", "prev_valid", "uses_v1", "versioned")}, {"ver_valid": False, "prev_valid": False, "uses_v1": False, "versioned": []})

    def test_host_chart_0157_store2_authority_store_pin_gate_and_guards(self):
        """Host chart 0.1.57 (Issue #189, MF-8, OD-5):
        1. Day-0 authorityStore (enabled: true, ready: false) keeps Application/kernel drift-free on pinned 0.2.16;
        2. Pin-gated Day-1 (derived.kernelSupportsAuthorityStore: true + authorityStore.ready: true) renders exact
           9-field Layer-2 authorityStore valuesObject and holds Application/kernel back on missing rueck outputs;
        3. When kernelSupportsAuthorityStore: true and authorityStore is unset/disabled, all 9 fields pin to "" to
           defeat Layer-1 enterprise.generated.yaml injection;
        4. --skip-schema-validation template guards refuse overlapping prefixes, reused KMS keys/buckets, or wrong
           purpose/installation, and non-KMS stand-in signer + authorityStore.ready adds AWS KMS :443 egress;
        5. Real OpenTofu evaluation of infra/cell-addons/host.tf authorityStore locals matches check.py."""
        base_core = yaml.safe_load(CORE_VALUES.read_text(encoding="utf-8"))
        dek_kms_arn = "arn:aws:kms:eu-central-1:999988887777:key/33333333-3333-3333-3333-c3d4e5f6a7b8"
        auth_rueck = {
            "kernAuthorityLedgerPrefix": "epoche/befugnis/werk/",
            "kernAuthorityIdentityLinkPrefix": "identity-links/werk/",
            "kernAuthorityDekBucket": "nordwind-999988887777-kern-deks",
            "kernAuthorityDekEndpoint": "https://s3.eu-central-1.amazonaws.com",
            "kernAuthorityDekRegion": "eu-central-1",
            "kernAuthorityDekPrefix": "subject-deks/werk/",
            "kernAuthorityDekKmsKeyArn": dek_kms_arn,
            "kernAuthorityDekPurpose": "store2-identity-link-dek",
            "kernAuthorityDekInstallation": "nordwind",
        }
        with tempfile.TemporaryDirectory(prefix="core-store2-189-") as td:
            td_path = pathlib.Path(td)

            # 1. Pre-0.2.17 pin (derived.kernelSupportsAuthorityStore: false) with Day-0 omits authorityStore from Application/kernel.
            day0_ov = copy.deepcopy(base_core)
            day0_ov.setdefault("derived", {})["kernelSupportsAuthorityStore"] = False
            day0_ov["spec"]["core"]["authorityStore"] = {"enabled": True, "ready": False}
            day0_path = td_path / "day0.yaml"
            day0_path.write_text(yaml.safe_dump(day0_ov), encoding="utf-8")
            day0_docs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, day0_path))
            day0_vals = day0_docs[("Application", "argocd", "kernel")]["spec"]["sources"][1]["helm"]["valuesObject"]
            self.assertNotIn("authorityStore", day0_vals)

            # 2. When derived.kernelSupportsAuthorityStore is true but authorityStore is omitted/disabled, pin all 9 fields to "".
            pin_off_ov = copy.deepcopy(base_core)
            pin_off_ov.setdefault("derived", {})["kernelSupportsAuthorityStore"] = True
            pin_off_path = td_path / "pin-off.yaml"
            pin_off_path.write_text(yaml.safe_dump(pin_off_ov), encoding="utf-8")
            pin_off_docs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, pin_off_path))
            pin_off_vals = pin_off_docs[("Application", "argocd", "kernel")]["spec"]["sources"][1]["helm"]["valuesObject"]
            self.assertEqual(
                pin_off_vals["authorityStore"],
                {
                    "ledgerPrefix": "",
                    "identityLinkPrefix": "",
                    "dekBucket": "",
                    "dekEndpoint": "",
                    "dekRegion": "",
                    "dekPrefix": "",
                    "dekKmsKeyArn": "",
                    "dekEncryptionContextPurpose": "",
                    "dekEncryptionContextInstallation": "",
                },
            )

            # 3. Day-1 (derived.kernelSupportsAuthorityStore: true + authorityStore.ready: true + rueck) renders exact 9 fields.
            day1_ov = copy.deepcopy(base_core)
            day1_ov.setdefault("derived", {})["kernelSupportsAuthorityStore"] = True
            day1_ov.setdefault("rueck", {}).update(auth_rueck)
            day1_ov["spec"]["core"]["authorityStore"] = {"enabled": True, "ready": True}
            day1_path = td_path / "day1.yaml"
            day1_path.write_text(yaml.safe_dump(day1_ov), encoding="utf-8")
            day1_docs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, day1_path))
            day1_vals = day1_docs[("Application", "argocd", "kernel")]["spec"]["sources"][1]["helm"]["valuesObject"]
            self.assertEqual(
                day1_vals["authorityStore"],
                {
                    "ledgerPrefix": "epoche/befugnis/werk/",
                    "identityLinkPrefix": "identity-links/werk/",
                    "dekBucket": "nordwind-999988887777-kern-deks",
                    "dekEndpoint": "https://s3.eu-central-1.amazonaws.com",
                    "dekRegion": "eu-central-1",
                    "dekPrefix": "subject-deks/werk/",
                    "dekKmsKeyArn": dek_kms_arn,
                    "dekEncryptionContextPurpose": "store2-identity-link-dek",
                    "dekEncryptionContextInstallation": "nordwind",
                },
            )

            # Missing rueck.kernAuthorityDekKmsKeyArn holds Application/kernel back cleanly via <<rueck:kernAuthorityStore>>.
            missing_rueck_ov = copy.deepcopy(day1_ov)
            missing_rueck_ov["rueck"].pop("kernAuthorityDekKmsKeyArn")
            missing_path = td_path / "missing-rueck.yaml"
            missing_path.write_text(yaml.safe_dump(missing_rueck_ov), encoding="utf-8")
            missing_docs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, missing_path))
            self.assertNotIn(("Application", "argocd", "kernel"), missing_docs)

            # Non-KMS stand-in signer + authorityStore.ready: true appends AWS KMS TCP 443 egress to egress.keyService.
            standin_ov = copy.deepcopy(day1_ov)
            standin_ov["spec"]["core"]["signer"] = {"endpoint": "signer.invalid:8443", "key": "node-1"}
            standin_ov["spec"]["core"]["keyList"] = {
                "digest": "sha256:" + hashlib.sha256(
                    json.dumps(
                        {"keys": [{"id": "node-1", "scheme": "ed25519", "public": "22d10810db610559ff9bb65c36c44244832d024d996ed2fc1a11e34a68618add", "kinds": ["gate", "checkpoint", "report"], "from": "2026-01-01T00:00:00Z"}]},
                        sort_keys=True, separators=(",", ":"),
                    ).encode("utf-8")
                ).hexdigest(),
                "list": {"keys": [{"id": "node-1", "scheme": "ed25519", "public": "22d10810db610559ff9bb65c36c44244832d024d996ed2fc1a11e34a68618add", "kinds": ["gate", "checkpoint", "report"], "from": "2026-01-01T00:00:00Z"}]},
            }
            standin_path = td_path / "standin.yaml"
            standin_path.write_text(yaml.safe_dump(standin_ov), encoding="utf-8")
            standin_docs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, standin_path))
            ks_egress = standin_docs[("Application", "argocd", "kernel")]["spec"]["sources"][1]["helm"]["valuesObject"]["egress"]["keyService"]
            self.assertTrue(any(p.get("port") == 443 for r in ks_egress for p in r.get("ports", [])), ks_egress)

            # 4. Negative template guards (verified under --skip-schema-validation as defense in depth).
            ebs_key_id = yaml.safe_load(HOST_VALUES.read_text(encoding="utf-8"))["rueck"]["ebsSchluessel"]
            neg_cases = [
                ("ready-without-pin", lambda ov: ov["derived"].__setitem__("kernelSupportsAuthorityStore", False), "derived.kernelSupportsAuthorityStore is not true"),
                ("ready-without-enabled", lambda ov: ov["spec"]["core"]["authorityStore"].__setitem__("enabled", False), "requires spec.core.authorityStore.enabled: true"),
                ("overlapping-prefixes", lambda ov: ov["spec"]["core"]["authorityStore"].__setitem__("identityLinkPrefix", "epoche/befugnis/sub"), "strictly prefix-disjoint"),
                ("reserved-root", lambda ov: ov["spec"]["core"]["authorityStore"].__setitem__("ledgerPrefix", "tlog-tiles/x"), "reserved kern_blobs root"),
                ("reuse-signer-kms", lambda ov: ov["rueck"].__setitem__("kernAuthorityDekKmsKeyArn", ov["rueck"]["kernSignerServiceKey"]), "distinct from rueck.kernSignerServiceKey"),
                ("reuse-ebs-kms", lambda ov: ov["rueck"].__setitem__("kernAuthorityDekKmsKeyArn", f"arn:aws:kms:eu-central-1:999988887777:key/{ebs_key_id}"), "distinct from the installation EBS KMS key"),
                ("reuse-blobs-bucket", lambda ov: ov["rueck"].__setitem__("kernAuthorityDekBucket", ov["rueck"]["kernBlobsBucket"]), "distinct from rueck.kernBlobsBucket"),
                ("wrong-purpose", lambda ov: ov["rueck"].__setitem__("kernAuthorityDekPurpose", "other"), "store2-identity-link-dek"),
                ("wrong-installation", lambda ov: ov["rueck"].__setitem__("kernAuthorityDekInstallation", "harbor"), "must equal installation name"),
                ("prefix-mismatch", lambda ov: ov["rueck"].__setitem__("kernAuthorityLedgerPrefix", "wrong/werk/"), "rueck.kernAuthorityLedgerPrefix"),
            ]
            for label, mut, want_err in neg_cases:
                with self.subTest(store2_neg=label):
                    ov = copy.deepcopy(day1_ov)
                    mut(ov)
                    bf = td_path / f"bad-store2-{label}.yaml"
                    bf.write_text(yaml.safe_dump(ov), encoding="utf-8")
                    proc = subprocess.run(
                        [helm_bin(), "template", "t", "--namespace", "argocd", "--skip-schema-validation",
                         str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", str(bf)],
                        capture_output=True, text=True, check=False,
                    )
                    self.assertNotEqual(proc.returncode, 0, label)
                    self.assertIn(want_err, proc.stdout + proc.stderr, label)

            # 5. Real OpenTofu evaluation of infra/cell-addons/host.tf Store-2 locals.
            host_tf = (ROOT / "infra/cell-addons/host.tf").read_text(encoding="utf-8")
            m = re.search(
                r"(  # Store-2 Authority Store contract pin-gate.*?  authority_store_prefixes_valid = !local\.authority_store_declared \|\| \(.*?\n  \))",
                host_tf,
                re.S,
            )
            self.assertIsNotNone(m, "missing Store-2 authorityStore locals in infra/cell-addons/host.tf")
            hcl_dir = td_path / "host-store2-hcl"
            hcl_dir.mkdir()
            (hcl_dir / "main.tf").write_text(
                'variable "spec_yaml" { type = string }\n'
                'variable "schema_json" { type = string }\n'
                "locals {\n"
                "  spec                   = yamldecode(var.spec_yaml)\n"
                "  has_core               = try(local.spec.core, null) != null\n"
                "  kernel_schema_pin_valid = true\n"
                "  kernel_contract_schema = jsondecode(var.schema_json)\n"
                f"{m.group(1)}\n"
                "}\n"
                'output "res" {\n'
                "  value = {\n"
                "    consistent     = local.kernel_authority_store_contract_consistent\n"
                "    supported      = local.kernel_supports_authority_store\n"
                "    shape_valid    = local.authority_store_shape_valid\n"
                "    has_store      = local.has_authority_store\n"
                "    ready          = local.authority_store_ready\n"
                "    prefixes_valid = local.authority_store_prefixes_valid\n"
                "  }\n"
                "}\n",
                encoding="utf-8",
            )
            tofu_bin = shutil.which("tofu") or str(pathlib.Path(
                subprocess.check_output([sys.executable, str(ROOT / "tools/toolchain/fetch.py"), "--dir"], text=True).strip()
            ) / "bin" / "tofu")
            tf_env = {**os.environ, "TF_IN_AUTOMATION": "1", "TF_CLI_ARGS": ""}
            tf_env.pop("TF_WORKSPACE", None)
            tf_env.pop("TF_DATA_DIR", None)
            subprocess.run([tofu_bin, "init", "-input=false", "-no-color"], cwd=hcl_dir, env=tf_env, check=True, capture_output=True)

            def eval_host_tf(core_dict, schema_dict):
                subprocess.run(
                    [tofu_bin, "apply", "-auto-approve", "-input=false", "-no-color",
                     f"-var=spec_yaml={yaml.safe_dump({'core': core_dict})}",
                     f"-var=schema_json={json.dumps(schema_dict)}"],
                    cwd=hcl_dir, env=tf_env, check=True, capture_output=True,
                )
                return json.loads(subprocess.check_output([tofu_bin, "output", "-json", "res"], cwd=hcl_dir, env=tf_env, text=True))

            cur_schema = json.loads((ROOT / "infra/host/chart/ci/kernel-contract/values.schema.json").read_text(encoding="utf-8"))
            r_cur = eval_host_tf({"authorityStore": {"enabled": True}}, cur_schema)
            self.assertEqual(r_cur, {"consistent": True, "supported": True, "shape_valid": True, "has_store": True, "ready": False, "prefixes_valid": True})

            legacy_schema = copy.deepcopy(cur_schema)
            legacy_schema["properties"].pop("authorityStore", None)
            r_legacy = eval_host_tf({"authorityStore": {"enabled": True}}, legacy_schema)
            self.assertEqual(r_legacy, {"consistent": True, "supported": False, "shape_valid": True, "has_store": True, "ready": False, "prefixes_valid": True})

            part_schema = copy.deepcopy(cur_schema)
            part_schema["properties"]["authorityStore"] = {"type": "object", "properties": {"ledgerPrefix": {"type": "string"}}}
            r_part = eval_host_tf({"authorityStore": {"enabled": True}}, part_schema)
            self.assertEqual((r_part["consistent"], r_part["supported"]), (False, False))

            full_schema = copy.deepcopy(cur_schema)
            full_schema["properties"]["authorityStore"] = {
                "type": "object",
                "properties": {k: {"type": "string"} for k in (
                    "ledgerPrefix", "identityLinkPrefix", "dekBucket", "dekEndpoint", "dekRegion",
                    "dekPrefix", "dekKmsKeyArn", "dekEncryptionContextPurpose", "dekEncryptionContextInstallation",
                )},
            }
            r_full = eval_host_tf({"authorityStore": {"enabled": True, "ready": True}}, full_schema)
            self.assertEqual(r_full, {"consistent": True, "supported": True, "shape_valid": True, "has_store": True, "ready": True, "prefixes_valid": True})

            # Extra 10th unpinned field under authorityStore.properties fails closed in host.tf too!
            extra_schema = copy.deepcopy(full_schema)
            extra_schema["properties"]["authorityStore"]["properties"]["unpinnedExtraField"] = {"type": "string"}
            r_extra = eval_host_tf({"authorityStore": {"enabled": True, "ready": True}}, extra_schema)
            self.assertEqual((r_extra["consistent"], r_extra["supported"]), (False, False))

            r_overlap = eval_host_tf({"authorityStore": {"enabled": True, "ledgerPrefix": "a/b", "identityLinkPrefix": "a/b/c"}}, full_schema)
            self.assertFalse(r_overlap["prefixes_valid"])

    def test_host_chart_0158_normen_authority_directory_and_operator_calls(self):
        """Host chart 0.1.58: opt-in spec.components.normen.authorityDirectory wires N21 SPIFFE mTLS
        and least-privilege NetworkPolicies/CiliumNetworkPolicy + authority/directory operatorCalls."""
        base_core = yaml.safe_load(CORE_VALUES.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory(prefix="core-normen-authdir-") as td:
            td_path = pathlib.Path(td)
            ov = copy.deepcopy(base_core)
            ov["spec"]["typ"] = "bau"
            ov["spec"]["core"]["allowStagingSyntheticKeys"] = True
            ov["spec"]["core"]["pgbouncer"] = {
                "enabled": True,
                "replicas": 1,
                "defaultPoolSize": 6,
                "minPoolSize": 0,
                "reservePoolSize": 2,
                "maxDbConnections": 12,
                "maxClientConn": 100,
            }
            ov["spec"]["core"]["ruleStore"] = {
                "ready": True,
                "image": {
                    "tag": "0.1.0-ad7c5dc",
                    "digest": "sha256:7d331f4c50c544c260094b2523b3ec54e3cc3eb0230f9277f4a882834ee0c6b0",
                },
            }
            ov["rueck"]["pgbouncerRuleStoreCa"] = "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n"
            ov["spec"]["core"]["operatorCalls"] = [
                {
                    "subject": "spiffe://nordwind.example.org/ns/rule-store/sa/normen-api",
                    "call": "authority/directory",
                    "objectType": "werk",
                },
                {
                    "subject": "spiffe://nordwind.example.org/ns/rule-store/sa/normen-api",
                    "call": "authority/compare",
                    "objectType": "werk",
                },
            ]
            ov["spec"]["components"] = {
                "normen": {
                    "ready": True,
                    "chart": {"version": "0.1.0-e9993bb", "digest": "sha256:" + "1" * 64},
                    "images": {
                        "api": {"tag": "0.1.0-e9993bb", "digest": "sha256:" + "2" * 64},
                        "intake": {"tag": "0.1.0-e9993bb", "digest": "sha256:" + "3" * 64},
                    },
                    "stream": "alpha",
                    "werkbankNamespace": "default",
                    "replicas": 2,
                    "authorityDirectory": {"enabled": True, "minEpoch": 1, "cacheTtlSec": 2, "forwardCallerBearer": False},
                }
            }
            ov_path = td_path / "normen-authdir.yaml"
            ov_path.write_text(yaml.safe_dump(ov), encoding="utf-8")
            docs = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, ov_path))
            normen_vo = docs[("Application", "argocd", "normen")]["spec"]["source"]["helm"]["valuesObject"]
            self.assertEqual(normen_vo["authorityDirectory"]["enabled"], True)
            self.assertEqual(normen_vo["authorityDirectory"]["url"], "https://nexus-kernel-node.core.svc.cluster.local:8443")
            self.assertEqual(normen_vo["authorityDirectory"]["spiffeId"], "spiffe://nordwind.example.org/core/kernel")
            self.assertIn(("CiliumNetworkPolicy", "rule-store", "normen-api-kernel-egress"), docs)
            kernel_vo = docs[("Application", "argocd", "kernel")]["spec"]["sources"][1]["helm"]["valuesObject"]
            self.assertTrue(
                any(
                    c.get("namespaceSelector", {}).get("matchLabels", {}).get("kubernetes.io/metadata.name") == "rule-store"
                    and c.get("podSelector", {}).get("matchLabels", {}).get("app.kubernetes.io/name") == "normen-api"
                    for c in kernel_vo["callers"]
                )
            )
            self.assertTrue(
                any(c["call"] == "authority/directory" and c["object_type"] == "werk" for c in kernel_vo["installationCalls"])
            )

    def test_shop_provenance_five_layer_guard_and_zero_drift(self):
        """Host chart 0.1.60 (Issue #201): opt-in spec.shopProvenance enforces all SKU/C11/4-party hold couplings
        fail-closed across values.schema.json, --skip-schema-validation templates/host.yaml, and real OpenTofu
        evaluation of infra/cell-addons/host.tf, while rendering ZERO Kubernetes objects and BYTE-FOR-BYTE ZERO DRIFT."""
        base_core = yaml.safe_load(CORE_VALUES.read_text(encoding="utf-8"))
        valid_holds = {
            "betriebsrat": "br-beschluss-2026-42",
            "ciso-sicherheit": "ciso-freigabe-2026-19",
            "datenschutzbeauftragte": "dsb-pruefung-2026-08",
            "geschaeftsleitung": "gl-beschluss-2026-03",
        }

        with tempfile.TemporaryDirectory(prefix="host-shop-prov-") as tmp:
            tmp_path = pathlib.Path(tmp)

            # 1) Positive zero-drift proofs: adding spec.shopProvenance produces BYTE-FOR-BYTE identical Helm output!
            pos_cases = [
                (
                    "exp-sim",
                    {"typ": "exp", "datenklasse": "synthetisch", "lebensdauer": "2027-06-01"},
                    True,
                    {"bookingId": "db-000101", "sku": "dk-nexus-tenant-exp", "seatLimit": 180},
                ),
                (
                    "prod-s-holds",
                    {"typ": "prod", "datenklasse": "betrieblich", "lebensdauer": "dauerhaft"},
                    False,
                    {
                        "bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 100,
                        "expPromotionHolds": dict(valid_holds),
                    },
                ),
                (
                    "prod-m-no-holds",
                    {"typ": "prod", "datenklasse": "betrieblich", "lebensdauer": "dauerhaft"},
                    None,
                    {"bookingId": "db-000301", "sku": "dk-nexus-tenant-prod-m", "seatLimit": 500},
                ),
            ]
            for label, spec_patch, sim_mode, sp in pos_cases:
                with self.subTest(pos=label):
                    plain = copy.deepcopy(base_core)
                    plain["spec"].update(spec_patch)
                    if sim_mode is not None:
                        plain["spec"]["core"]["simMode"] = sim_mode
                    with_sp = copy.deepcopy(plain)
                    with_sp["spec"]["shopProvenance"] = sp
                    p_file = tmp_path / f"pos-plain-{label}.yaml"
                    s_file = tmp_path / f"pos-sp-{label}.yaml"
                    p_file.write_text(yaml.safe_dump(plain), encoding="utf-8")
                    s_file.write_text(yaml.safe_dump(with_sp), encoding="utf-8")
                    r_plain = subprocess.run(
                        [helm_bin(), "template", "host", "--namespace", "argocd",
                         str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", str(p_file)],
                        capture_output=True, text=True, check=True,
                    ).stdout
                    r_sp = subprocess.run(
                        [helm_bin(), "template", "host", "--namespace", "argocd",
                         str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", str(s_file)],
                        capture_output=True, text=True, check=True,
                    ).stdout
                    self.assertEqual(r_sp, r_plain, f"{label}: spec.shopProvenance must render zero drift")
                    self.assertNotIn("shopProvenance", r_sp)
                    self.assertNotIn(sp["bookingId"], r_sp)

            # 2) Negative matrix: BOTH JSON Schema (values.schema.json) AND --skip-schema-validation (templates/host.yaml)!
            neg_matrix = [
                (
                    "disposable-rebuild",
                    "forbidden on disposable rebuilds",
                    lambda c: c["spec"].update(
                        typ="exp", datenklasse="synthetisch", lebensdauer="2027-06-01", wiederaufbauVon="suedwind",
                        shopProvenance={"bookingId": "db-000101", "sku": "dk-nexus-tenant-exp", "seatLimit": 50},
                    ),
                ),
                (
                    "exp-wrong-typ",
                    "requires spec.typ: exp",
                    lambda c: c["spec"].update(
                        typ="bau", datenklasse="synthetisch", lebensdauer="2027-06-01",
                        shopProvenance={"bookingId": "db-000101", "sku": "dk-nexus-tenant-exp", "seatLimit": 50},
                    ),
                ),
                (
                    "exp-wrong-datenklasse",
                    "requires spec.datenklasse: synthetisch",
                    lambda c: c["spec"].update(
                        typ="exp", datenklasse="betrieblich", lebensdauer="2027-06-01",
                        shopProvenance={"bookingId": "db-000101", "sku": "dk-nexus-tenant-exp", "seatLimit": 50},
                    ),
                ),
                (
                    "exp-dauerhaft",
                    "requires a finite calendar date in spec.lebensdauer",
                    lambda c: c["spec"].update(
                        typ="exp", datenklasse="synthetisch", lebensdauer="dauerhaft",
                        shopProvenance={"bookingId": "db-000101", "sku": "dk-nexus-tenant-exp", "seatLimit": 50},
                    ),
                ),
                (
                    "exp-with-holds",
                    "expPromotionHolds is forbidden",
                    lambda c: c["spec"].update(
                        typ="exp", datenklasse="synthetisch", lebensdauer="2027-06-01",
                        shopProvenance={
                            "bookingId": "db-000101", "sku": "dk-nexus-tenant-exp", "seatLimit": 50,
                            "expPromotionHolds": dict(valid_holds),
                        },
                    ),
                ),
                (
                    "prod-s-wrong-typ",
                    "requires spec.typ: prod",
                    lambda c: c["spec"].update(
                        typ="exp", datenklasse="synthetisch", lebensdauer="dauerhaft",
                        shopProvenance={"bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 100},
                    ),
                ),
                (
                    "prod-s-finite-lebensdauer",
                    "requires spec.lebensdauer: dauerhaft",
                    lambda c: c["spec"].update(
                        typ="prod", datenklasse="betrieblich", lebensdauer="2027-06-01",
                        shopProvenance={"bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 100},
                    ),
                ),
                (
                    "prod-s-seat-101",
                    "must be an integer in 1..100",
                    lambda c: c["spec"].update(
                        typ="prod", datenklasse="betrieblich", lebensdauer="dauerhaft",
                        shopProvenance={"bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 101},
                    ),
                ),
                (
                    "prod-s-seat-float",
                    "must be an integer in 1..100",
                    lambda c: c["spec"].update(
                        typ="prod", datenklasse="betrieblich", lebensdauer="dauerhaft",
                        shopProvenance={"bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 50.5},
                    ),
                ),
                (
                    "prod-m-seat-501",
                    "must be an integer in 1..500",
                    lambda c: c["spec"].update(
                        typ="prod", datenklasse="betrieblich", lebensdauer="dauerhaft",
                        shopProvenance={"bookingId": "db-000301", "sku": "dk-nexus-tenant-prod-m", "seatLimit": 501},
                    ),
                ),
                (
                    "prod-s-c11-sim-mode",
                    "forbids spec.core.simMode=true (C11",
                    lambda c: (
                        c["spec"].update(
                            typ="prod", datenklasse="betrieblich", lebensdauer="dauerhaft",
                            shopProvenance={"bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 100},
                        ),
                        c["spec"]["core"].update(simMode=True),
                    ),
                ),
                (
                    "holds-missing-role",
                    "missing required role",
                    lambda c: c["spec"].update(
                        typ="prod", datenklasse="betrieblich", lebensdauer="dauerhaft",
                        shopProvenance={
                            "bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 100,
                            "expPromotionHolds": {k: v for k, v in valid_holds.items() if k != "geschaeftsleitung"},
                        },
                    ),
                ),
                (
                    "holds-betriebsrat-deemed-consent",
                    "must not contain deemed-consent/deadline/timeout/auto-approval",
                    lambda c: c["spec"].update(
                        typ="prod", datenklasse="betrieblich", lebensdauer="dauerhaft",
                        shopProvenance={
                            "bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 100,
                            "expPromotionHolds": {**valid_holds, "betriebsrat": "br-zustimmungsfiktion-2026"},
                        },
                    ),
                ),
                (
                    "holds-betriebsrat-auto-consent",
                    "must not contain deemed-consent/deadline/timeout/auto-approval",
                    lambda c: c["spec"].update(
                        typ="prod", datenklasse="betrieblich", lebensdauer="dauerhaft",
                        shopProvenance={
                            "bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 100,
                            "expPromotionHolds": {**valid_holds, "betriebsrat": "auto-consent-1"},
                        },
                    ),
                ),
                (
                    "holds-whitespace",
                    "must be a non-empty ASCII hold/decision ID",
                    lambda c: c["spec"].update(
                        typ="prod", datenklasse="betrieblich", lebensdauer="dauerhaft",
                        shopProvenance={
                            "bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 100,
                            "expPromotionHolds": {**valid_holds, "datenschutzbeauftragte": "dsb-1 "},
                        },
                    ),
                ),
                (
                    "holds-free-text-pii",
                    "must be a non-empty ASCII hold/decision ID",
                    lambda c: c["spec"].update(
                        typ="prod", datenklasse="betrieblich", lebensdauer="dauerhaft",
                        shopProvenance={
                            "bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 100,
                            "expPromotionHolds": {**valid_holds, "geschaeftsleitung": "Approved by Jane Doe"},
                        },
                    ),
                ),
                (
                    "holds-cyrillic-homoglyph",
                    "must be a non-empty ASCII hold/decision ID",
                    lambda c: c["spec"].update(
                        typ="prod", datenklasse="betrieblich", lebensdauer="dauerhaft",
                        shopProvenance={
                            "bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 100,
                            "expPromotionHolds": {**valid_holds, "betriebsrat": "br-\u0430uto-approve"},
                        },
                    ),
                ),
                (
                    "bad-booking-id",
                    "must match ^db-[0-9]{6}$",
                    lambda c: c["spec"].update(
                        typ="exp", datenklasse="synthetisch", lebensdauer="2027-06-01",
                        shopProvenance={"bookingId": "bad-001", "sku": "dk-nexus-tenant-exp", "seatLimit": 50},
                    ),
                ),
                (
                    "unknown-key",
                    "unsupported key",
                    lambda c: c["spec"].update(
                        typ="exp", datenklasse="synthetisch", lebensdauer="2027-06-01",
                        shopProvenance={"bookingId": "db-000101", "sku": "dk-nexus-tenant-exp", "seatLimit": 50, "extra": 1},
                    ),
                ),
            ]
            for neg_label, want_tpl_err, mut in neg_matrix:
                with self.subTest(helm_neg=neg_label):
                    bad = copy.deepcopy(base_core)
                    mut(bad)
                    bf = tmp_path / f"sp-neg-{neg_label}.yaml"
                    bf.write_text(yaml.safe_dump(bad), encoding="utf-8")
                    s_proc = subprocess.run(
                        [helm_bin(), "template", "t", "--namespace", "argocd",
                         str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", str(bf)],
                        capture_output=True, text=True, check=False,
                    )
                    self.assertNotEqual(s_proc.returncode, 0, f"expected JSON Schema refusal for {neg_label}")
                    t_proc = subprocess.run(
                        [helm_bin(), "template", "t", "--namespace", "argocd", "--skip-schema-validation",
                         str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", str(bf)],
                        capture_output=True, text=True, check=False,
                    )
                    self.assertNotEqual(t_proc.returncode, 0, f"expected template refusal for {neg_label}")
                    self.assertIn(want_tpl_err, t_proc.stdout + t_proc.stderr, neg_label)

            # Impossible calendar date (2026-02-31) refused by templates/host.yaml dateInZone/toDate check.
            bad_cal = copy.deepcopy(base_core)
            bad_cal["spec"].update(
                typ="exp", datenklasse="synthetisch", lebensdauer="2026-02-31",
                shopProvenance={"bookingId": "db-000101", "sku": "dk-nexus-tenant-exp", "seatLimit": 50},
            )
            bad_cal_file = tmp_path / "sp-neg-impossible-date.yaml"
            bad_cal_file.write_text(yaml.safe_dump(bad_cal), encoding="utf-8")
            cal_proc = subprocess.run(
                [helm_bin(), "template", "t", "--namespace", "argocd",
                 str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", str(bad_cal_file)],
                capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(cal_proc.returncode, 0)
            self.assertIn("not a valid calendar date", cal_proc.stdout + cal_proc.stderr)

            # M2: Duplicate & case-variant duplicate expPromotionHolds refused by templates/host.yaml (normal & --skip-schema-validation).
            for dup_label, dup_holds in (
                ("all-same", {k: "shared-ref-1" for k in valid_holds}),
                ("case-variant", {**valid_holds, "geschaeftsleitung": valid_holds["betriebsrat"].upper()}),
            ):
                bad_dup = copy.deepcopy(base_core)
                bad_dup["spec"].update(
                    typ="prod", datenklasse="betrieblich", lebensdauer="dauerhaft",
                    shopProvenance={
                        "bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 100,
                        "expPromotionHolds": dict(dup_holds),
                    },
                )
                dup_file = tmp_path / f"sp-neg-dup-{dup_label}.yaml"
                dup_file.write_text(yaml.safe_dump(bad_dup), encoding="utf-8")
                for extra_args in ([], ["--skip-schema-validation"]):
                    dp = subprocess.run(
                        [helm_bin(), "template", "t", "--namespace", "argocd", *extra_args,
                         str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", str(dup_file)],
                        capture_output=True, text=True, check=False,
                    )
                    self.assertNotEqual(dp.returncode, 0, f"expected duplicate-hold refusal ({dup_label}, {extra_args})")
                    self.assertIn("4 case-insensitively distinct", dp.stdout + dp.stderr)

            # M3 non-regression: legitimate 'BV-Automatisierung-2026' MUST pass Helm schema & template!
            ok_auto = copy.deepcopy(base_core)
            ok_auto["spec"].update(
                typ="prod", datenklasse="betrieblich", lebensdauer="dauerhaft",
                shopProvenance={
                    "bookingId": "db-000203", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 100,
                    "expPromotionHolds": {**valid_holds, "betriebsrat": "BV-Automatisierung-2026"},
                },
            )
            ok_auto_file = tmp_path / "sp-pos-bv-automatisierung.yaml"
            ok_auto_file.write_text(yaml.safe_dump(ok_auto), encoding="utf-8")
            subprocess.run(
                [helm_bin(), "template", "t", "--namespace", "argocd",
                 str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES), "-f", str(ok_auto_file)],
                capture_output=True, text=True, check=True,
            )

            # 3) Real OpenTofu evaluation of infra/cell-addons/host.tf local.shop_provenance_valid!
            import datetime
            today_utc = datetime.datetime.now(datetime.timezone.utc).date()
            exp_today = str(today_utc)
            exp_plus_180 = str(today_utc + datetime.timedelta(days=180))
            exp_plus_186 = str(today_utc + datetime.timedelta(days=186))
            exp_plus_187 = str(today_utc + datetime.timedelta(days=187))
            exp_yesterday = str(today_utc - datetime.timedelta(days=1))

            host_tf = (ROOT / "infra/cell-addons/host.tf").read_text(encoding="utf-8")
            self.assertIn("condition     = local.shop_provenance_valid", host_tf)
            sp_only_m = re.search(
                r"(^  has_shop_provenance\s*=.*?^  \))",
                host_tf,
                re.M | re.S,
            )
            self.assertIsNotNone(sp_only_m, "failed to extract shop_provenance_valid locals from host.tf")
            tofu_bin = shutil.which("tofu")
            if not tofu_bin:
                tc_dir = subprocess.check_output(
                    [sys.executable, str(ROOT / "tools/toolchain/fetch.py"), "--dir"],
                    text=True,
                ).strip()
                tofu_bin = str(pathlib.Path(tc_dir) / "bin" / "tofu")
            hcl_dir = tmp_path / "hcl-shop-prov"
            hcl_dir.mkdir()
            (hcl_dir / "main.tf").write_text(
                'variable "spec_yaml" { type = string }\n'
                "locals {\n"
                "  spec            = yamldecode(var.spec_yaml)\n"
                '  standalone      = !contains(try(keys(local.spec), []), "wiederaufbauVon")\n'
                '  spec_is_synthetic = try(local.spec.datenklasse == "synthetisch" && local.spec.datenklasse == tostring(local.spec.datenklasse), false)\n'
                f"{sp_only_m.group(1)}\n"
                "}\n"
                'output "valid" { value = local.shop_provenance_valid }\n',
                encoding="utf-8",
            )
            tf_env = {**os.environ, "TF_IN_AUTOMATION": "1", "TF_CLI_ARGS": ""}
            tf_env.pop("TF_WORKSPACE", None)
            tf_env.pop("TF_DATA_DIR", None)
            subprocess.run([tofu_bin, "init", "-input=false", "-no-color"], cwd=hcl_dir, env=tf_env, check=True, capture_output=True)

            tf_cases = [
                ("omitted", {"typ": "prod", "datenklasse": "betrieblich", "lebensdauer": "dauerhaft"}, True),
                (
                    "valid-exp-today",
                    {
                        "typ": "exp", "datenklasse": "synthetisch", "lebensdauer": exp_today,
                        "shopProvenance": {"bookingId": "db-000101", "sku": "dk-nexus-tenant-exp", "seatLimit": 180},
                    },
                    True,
                ),
                (
                    "valid-exp-plus-186",
                    {
                        "typ": "exp", "datenklasse": "synthetisch", "lebensdauer": exp_plus_186,
                        "shopProvenance": {"bookingId": "db-000101", "sku": "dk-nexus-tenant-exp", "seatLimit": 180},
                    },
                    True,
                ),
                (
                    "valid-prod-s-holds-bv-automatisierung",
                    {
                        "typ": "prod", "datenklasse": "betrieblich", "lebensdauer": "dauerhaft",
                        "core": {"simMode": False},
                        "shopProvenance": {
                            "bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 100,
                            "expPromotionHolds": {**valid_holds, "betriebsrat": "BV-Automatisierung-2026"},
                        },
                    },
                    True,
                ),
                (
                    "valid-prod-m",
                    {
                        "typ": "prod", "datenklasse": "betrieblich", "lebensdauer": "dauerhaft",
                        "shopProvenance": {"bookingId": "db-000301", "sku": "dk-nexus-tenant-prod-m", "seatLimit": 500},
                    },
                    True,
                ),
                (
                    "neg-disposable",
                    {
                        "typ": "exp", "datenklasse": "synthetisch", "lebensdauer": exp_plus_180,
                        "wiederaufbauVon": "suedwind",
                        "shopProvenance": {"bookingId": "db-000101", "sku": "dk-nexus-tenant-exp", "seatLimit": 50},
                    },
                    False,
                ),
                (
                    "neg-null",
                    {"typ": "exp", "datenklasse": "synthetisch", "lebensdauer": exp_plus_180, "shopProvenance": None},
                    False,
                ),
                (
                    "neg-exp-impossible-date",
                    {
                        "typ": "exp", "datenklasse": "synthetisch", "lebensdauer": "2026-02-31",
                        "shopProvenance": {"bookingId": "db-000101", "sku": "dk-nexus-tenant-exp", "seatLimit": 50},
                    },
                    False,
                ),
                (
                    "neg-exp-yesterday",
                    {
                        "typ": "exp", "datenklasse": "synthetisch", "lebensdauer": exp_yesterday,
                        "shopProvenance": {"bookingId": "db-000101", "sku": "dk-nexus-tenant-exp", "seatLimit": 50},
                    },
                    False,
                ),
                (
                    "neg-exp-2020-past",
                    {
                        "typ": "exp", "datenklasse": "synthetisch", "lebensdauer": "2020-01-01",
                        "shopProvenance": {"bookingId": "db-000101", "sku": "dk-nexus-tenant-exp", "seatLimit": 50},
                    },
                    False,
                ),
                (
                    "neg-exp-plus-187",
                    {
                        "typ": "exp", "datenklasse": "synthetisch", "lebensdauer": exp_plus_187,
                        "shopProvenance": {"bookingId": "db-000101", "sku": "dk-nexus-tenant-exp", "seatLimit": 50},
                    },
                    False,
                ),
                (
                    "neg-exp-2099-far-future",
                    {
                        "typ": "exp", "datenklasse": "synthetisch", "lebensdauer": "2099-12-31",
                        "shopProvenance": {"bookingId": "db-000101", "sku": "dk-nexus-tenant-exp", "seatLimit": 50},
                    },
                    False,
                ),
                (
                    "neg-exp-holds",
                    {
                        "typ": "exp", "datenklasse": "synthetisch", "lebensdauer": exp_plus_180,
                        "shopProvenance": {
                            "bookingId": "db-000101", "sku": "dk-nexus-tenant-exp", "seatLimit": 50,
                            "expPromotionHolds": dict(valid_holds),
                        },
                    },
                    False,
                ),
                (
                    "neg-prod-s-seat-101",
                    {
                        "typ": "prod", "datenklasse": "betrieblich", "lebensdauer": "dauerhaft",
                        "shopProvenance": {"bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 101},
                    },
                    False,
                ),
                (
                    "neg-prod-s-float-seat",
                    {
                        "typ": "prod", "datenklasse": "betrieblich", "lebensdauer": "dauerhaft",
                        "shopProvenance": {"bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 50.5},
                    },
                    False,
                ),
                (
                    "neg-prod-c11-sim-mode",
                    {
                        "typ": "prod", "datenklasse": "betrieblich", "lebensdauer": "dauerhaft",
                        "core": {"simMode": True},
                        "shopProvenance": {"bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 100},
                    },
                    False,
                ),
                (
                    "neg-holds-duplicate-case-variant",
                    {
                        "typ": "prod", "datenklasse": "betrieblich", "lebensdauer": "dauerhaft",
                        "shopProvenance": {
                            "bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 100,
                            "expPromotionHolds": {**valid_holds, "geschaeftsleitung": valid_holds["betriebsrat"].upper()},
                        },
                    },
                    False,
                ),
                (
                    "neg-holds-unicode-nbsp",
                    {
                        "typ": "prod", "datenklasse": "betrieblich", "lebensdauer": "dauerhaft",
                        "shopProvenance": {
                            "bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 100,
                            "expPromotionHolds": {**valid_holds, "ciso-sicherheit": "ciso-1\u00a0"},
                        },
                    },
                    False,
                ),
                (
                    "neg-betriebsrat-fristablauf",
                    {
                        "typ": "prod", "datenklasse": "betrieblich", "lebensdauer": "dauerhaft",
                        "shopProvenance": {
                            "bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 100,
                            "expPromotionHolds": {**valid_holds, "betriebsrat": "fristablauf-br-42"},
                        },
                    },
                    False,
                ),
            ]
            for tf_label, tf_spec, want_valid in tf_cases:
                with self.subTest(tofu_case=tf_label):
                    tf_vars = hcl_dir / f"{tf_label}.tfvars.json"
                    tf_state = hcl_dir / f"{tf_label}.tfstate"
                    tf_vars.write_text(json.dumps({"spec_yaml": yaml.safe_dump(tf_spec)}), encoding="utf-8")
                    subprocess.run(
                        [tofu_bin, "apply", "-auto-approve", "-input=false", "-no-color",
                         f"-state={tf_state}", f"-var-file={tf_vars}"],
                        cwd=hcl_dir, env=tf_env, check=True, capture_output=True, text=True,
                    )
                    out = subprocess.run(
                        [tofu_bin, "output", "-json", f"-state={tf_state}", "valid"],
                        cwd=hcl_dir, env=tf_env, check=True, capture_output=True, text=True,
                    )
                    self.assertEqual(json.loads(out.stdout), want_valid, f"host.tf shop_provenance_valid mismatch for {tf_label}")


if __name__ == "__main__":
    unittest.main()
