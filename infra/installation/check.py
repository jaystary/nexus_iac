#!/usr/bin/env python3
"""Offline checks and generator-drift tests for infra/installation (SPEC.md section 5, Issue #7).

Usage:
    check.py                  run all checks (requires jv, tofu, and terragrunt on PATH)
    check.py --update-golden  regenerate golden/nordwind.installation.yaml via Terragrunt + OpenTofu

Validates rendered installation.yaml documents against the pinned workspace-layer Draft 2020-12 schema
using the toolchain-pinned `jv` binary.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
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

ROOT_DIR = pathlib.Path(__file__).resolve().parent
REPO_DIR = ROOT_DIR.parents[1]
SCHEMA_FILE = ROOT_DIR / "schema" / "installation.schema.json"
PIN_FILE = ROOT_DIR / "schema" / "PIN.json"
GOLDEN_FILE = ROOT_DIR / "golden" / "nordwind.installation.yaml"
IMAGES_TXT = REPO_DIR / "infra" / "spiegel" / "images.txt"


def require_tool(name: str) -> str:
    found = shutil.which(name)
    if not found:
        raise RuntimeError(f"required toolchain binary not found on PATH: {name}")
    return found


def jv_validate(jv_bin: str, schema: pathlib.Path, instance_yaml: str) -> tuple[int, str]:
    """Validate a YAML document against a JSON Schema file with jv; returns (rc, combined_output)."""
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8", delete=False) as tmp:
        tmp.write(instance_yaml)
        tmp_path = pathlib.Path(tmp.name)
    try:
        proc = subprocess.run(
            [jv_bin, str(schema), str(tmp_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        return proc.returncode, (proc.stdout + proc.stderr).strip()
    finally:
        tmp_path.unlink(missing_ok=True)


def terragrunt_inputs(terragrunt_bin: str, installation: str, unit_dir: pathlib.Path = ROOT_DIR) -> dict:
    env = os.environ.copy()
    env["INSTALLATION"] = installation
    env["TG_NO_COLOR"] = "true"
    proc = subprocess.run(
        [
            terragrunt_bin,
            "render",
            "--working-dir",
            str(unit_dir),
            "--no-dependency-outputs",
            "--json",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"terragrunt render failed:\n{proc.stdout}{proc.stderr}")
    return dict(json.loads(proc.stdout)["inputs"])


def render_with_tofu(
    tofu_bin: str,
    tfvars: dict,
    main_tf_override: str | None = None,
) -> tuple[int, str, str]:
    """Run real OpenTofu in an isolated temp copy with local backend; returns (rc, yaml_out, stderr)."""
    with tempfile.TemporaryDirectory(prefix="nw-inst-render-") as tmp:
        workdir = pathlib.Path(tmp)
        shutil.copy2(ROOT_DIR / "variables.tf", workdir / "variables.tf")
        shutil.copy2(ROOT_DIR / "outputs.tf", workdir / "outputs.tf")
        raw_main = (ROOT_DIR / "main.tf").read_text(encoding="utf-8") if main_tf_override is None else main_tf_override
        local_main = re.sub(r'(?ms)^\s*backend\s+"s3"\s*\{.*?\n\s*\}\n?', "", raw_main)
        (workdir / "main.tf").write_text(local_main, encoding="utf-8")

        vars_payload = dict(tfvars)
        vars_payload.setdefault("images_txt_path", str(IMAGES_TXT))
        vars_payload.setdefault("schema_path", str(SCHEMA_FILE))
        vars_file = workdir / "vars.tfvars.json"
        vars_file.write_text(json.dumps(vars_payload, indent=2) + "\n", encoding="utf-8")

        env = os.environ.copy()
        env["TF_IN_AUTOMATION"] = "1"
        env["TF_CLI_ARGS"] = ""
        env.pop("TF_WORKSPACE", None)
        env.pop("TF_DATA_DIR", None)

        init_proc = subprocess.run(
            [tofu_bin, "init", "-input=false", "-no-color"],
            cwd=workdir,
            env=env,
            capture_output=True,
            check=False,
        )
        if init_proc.returncode != 0:
            return init_proc.returncode, "", (init_proc.stdout + init_proc.stderr).decode("utf-8", errors="replace")

        apply_proc = subprocess.run(
            [tofu_bin, "apply", "-auto-approve", "-input=false", "-no-color", f"-var-file={vars_file}"],
            cwd=workdir,
            env=env,
            capture_output=True,
            check=False,
        )
        if apply_proc.returncode != 0:
            return apply_proc.returncode, "", (apply_proc.stdout + apply_proc.stderr).decode("utf-8", errors="replace")

        out_proc = subprocess.run(
            [tofu_bin, "output", "-raw", "installation_yaml"],
            cwd=workdir,
            env=env,
            capture_output=True,
            check=False,
        )
        return out_proc.returncode, out_proc.stdout.decode("utf-8"), out_proc.stderr.decode("utf-8", errors="replace")


def second_installation_manifest() -> dict:
    """Disjoint invented second installation manifest rendered through the real Terragrunt unit."""
    pin = json.loads(PIN_FILE.read_text(encoding="utf-8"))
    manifest = yaml.safe_load((REPO_DIR / "infra" / "installationen" / "nordwind.yaml").read_text(encoding="utf-8"))
    manifest["metadata"]["name"] = "suedsee"
    spec = manifest["spec"]
    spec["factory"] = "hafen"
    spec["trustDomain"] = "suedsee.example.org"
    spec["namen"]["praefix"] = "suedsee"
    spec["registry"]["pfad"] = ""
    spec["eintritt"]["domain"] = "streams.suedsee.internal"
    spec["eintritt"]["appDomain"] = "apps.suedsee.example"
    spec["identity"] = {
        "realm": "suedsee",
        "groupClaim": "realm_groups",
        "groupScheme": "/org/{factory}/ws/{stream}/{role}",
        "controllerClientId": "suedsee-controller",
        "streams": ["versand"],
    }
    spec["git"] = {
        "declarationRepo": "suedsee/declarations",
        "statusContext": "hafen-ws",
    }
    spec["workspaces"] = {
        "labelPrefix": "ws.suedsee.example.org",
        "installationReady": False,
        "installationChart": {
            "commit": pin["commit"],
            "version": f"0.1.6-{pin['commit'][:7]}",
            "digest": "sha256:" + "7" * 64,
        },
        "controller": {
            "namespace": "ctrl-suedsee",
            "serviceAccount": "suedsee-ctrl-sa",
            "webhookSecretName": "suedsee-webhook-hmac",
            "image": {"tag": f"0.1.6-{pin['commit'][:7]}", "digest": "sha256:" + "8" * 64},
        },
        "connect": {
            "clientId": "suedsee-connect",
            "hostname": "portal.streams.suedsee.internal",
            "entryPort": 8443,
            "rightsFile": "enterprise/hafen.yaml",
            "credentialsSecretName": "suedsee-connect-oauth2",
            "secretVersion": 2,
        },
        "catalogSources": ["oci://999988887777.dkr.ecr.eu-central-1.amazonaws.com/spiegel/catalog"],
        "modelTokensPerDay": 25000000,
        "capacity": {"cpu": "64", "memory": "256Gi"},
        "sizes": {
            "medium": {
                "controlPlane": {"cpu": "1", "memory": "2Gi", "storage": "10Gi", "ephemeralStorage": "4Gi"},
                "workloads": {
                    "cpu": "4",
                    "memory": "8Gi",
                    "storage": "40Gi",
                    "ephemeralStorage": "20Gi",
                    "pods": 60,
                    "claims": 20,
                    "objects": 100,
                },
            }
        },
        "rings": {
            "0": {
                "vclusterVersion": "0.38.0",
                "boundaryChart": {"version": f"0.1.1-{pin['commit'][:7]}", "digest": "sha256:" + "5" * 64},
                "kubernetesVersion": "1.35.10",
                "corednsVersion": "1.15.0",
            },
            "1": {
                "vclusterVersion": "0.38.0",
                "boundaryChart": {"version": "0.1.1", "digest": "sha256:" + "6" * 64},
                "kubernetesVersion": "1.36.6",
                "corednsVersion": "1.15.0",
                "rewriteHostsVersion": "3.24.2",
                "snapshotVersion": "3.15.2-alpine3.24",
            },
        },
        "dataClasses": ["open", "internal", "secret"],
        "hostedModelClearance": "internal",
        "declassifications": [{"stream": "versand", "service": "export-api", "outputDataClass": "open"}],
        "snapshots": {"everyHours": 12, "keep": 14},
        "runtimesAllowed": ["runc", "kata-clh-runtime-rs"],
    }
    return manifest


class InstallationRootTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.jv = require_tool("jv")
        cls.tofu = require_tool("tofu")
        cls.terragrunt = require_tool("terragrunt")

    def test_schema_pin_matches_sha256_and_metaschema(self):
        pin = json.loads(PIN_FILE.read_text(encoding="utf-8"))
        self.assertEqual(set(pin.keys()), {"repo", "commit", "path", "sha256"})
        self.assertEqual(pin["repo"], "nexus-workspaces")
        self.assertRegex(pin["commit"], r"^[0-9a-f]{40}$")
        self.assertEqual(pin["path"], "schemas/installation.schema.json")
        actual = hashlib.sha256(SCHEMA_FILE.read_bytes()).hexdigest()
        self.assertEqual(actual, pin["sha256"])
        proc = subprocess.run([self.jv, str(SCHEMA_FILE)], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_output_only_no_resources_or_providers(self):
        self.assertEqual(list(ROOT_DIR.glob("*.tf.json")), [])
        tf_files = sorted(ROOT_DIR.glob("*.tf"))
        self.assertTrue(tf_files)
        forbidden = (
            r'(?m)^\s*resource\s+"',
            r'(?m)^\s*provider\s+"',
            r'(?m)^\s*data\s+"',
            r'(?m)^\s*ephemeral\s+"',
            r'(?m)^\s*module\s+"',
            r'(?m)^\s*required_providers\s*\{',
            r'(?m)^\s*import\s*\{',
        )
        for tf_file in tf_files:
            text = tf_file.read_text(encoding="utf-8")
            for pattern in forbidden:
                self.assertIsNone(re.search(pattern, text), f"{tf_file.name} matched forbidden {pattern}")

    def test_nordwind_render_golden_drift_and_schema(self):
        inputs = terragrunt_inputs(self.terragrunt, "nordwind")
        rc, rendered, err = render_with_tofu(self.tofu, inputs)
        self.assertEqual(rc, 0, err)

        jv_rc, jv_out = jv_validate(self.jv, SCHEMA_FILE, rendered)
        self.assertEqual(jv_rc, 0, jv_out)

        self.assertTrue(GOLDEN_FILE.is_file(), f"missing {GOLDEN_FILE}; run check.py --update-golden")
        self.assertEqual(
            rendered,
            GOLDEN_FILE.read_text(encoding="utf-8"),
            "fresh OpenTofu render differs from golden/nordwind.installation.yaml; run check.py --update-golden if intended",
        )
        # Standalone invariant: nordwind (without spec.core) omits core completely and keeps fallback tokenProxyPath.
        inst = yaml.safe_load(rendered)["installation"]
        self.assertNotIn("core", inst)
        self.assertEqual(inst["identity"]["tokenProxyPath"], "/identity/token")
        # Connect invariant: nordwind emits installation.connect with clientId only (IaC-only fields stay out).
        self.assertEqual(inst["connect"], {"clientId": "workspace-connect"})
        # Budgets invariant: nordwind omits installation.budgets by default (zero drift).
        self.assertNotIn("budgets", inst)
        # Without spec.eintritt.appDomain the entry carries no appDomain (no application of a Stream can be declared).
        self.assertNotIn("appDomain", inst["entry"])
        # Sandboxed bridge invariant: nordwind forwards nestedVirtualization=true and instanceFamilies=[m7i].
        self.assertIs(inst["pools"]["own"]["sandboxedNestedVirtualization"], True)
        self.assertEqual(inst["pools"]["own"]["sandboxedInstanceFamilies"], ["m7i"])

    def test_harbor_render_validates_against_schema_with_enterprise_classes(self):
        """Render infra/installationen/harbor.yaml through Terragrunt + OpenTofu and verify enterprise coordinates (Issue #50)."""
        inputs = terragrunt_inputs(self.terragrunt, "harbor")
        rc, rendered, err = render_with_tofu(self.tofu, inputs)
        self.assertEqual(rc, 0, err)

        jv_rc, jv_out = jv_validate(self.jv, SCHEMA_FILE, rendered)
        self.assertEqual(jv_rc, 0, jv_out)
        self.assertNotIn("nordwind", rendered)

        inst = yaml.safe_load(rendered)["installation"]
        self.assertEqual(inst["name"], "harbor")
        self.assertEqual(inst["factory"], "harbor")
        self.assertEqual(inst["dataClasses"], ["public", "normal", "vertraulich", "streng-vertraulich", "besonders"])
        self.assertEqual(inst["hostedModelClearance"], "normal")
        self.assertEqual(inst["labelPrefix"], "workspaces.harbor.example")
        self.assertEqual(inst["registry"]["url"], "oci://999988887777.dkr.ecr.eu-central-1.amazonaws.com/harbor/spiegel")
        self.assertEqual(inst["entry"]["domain"], "streams.harbor.internal")
        self.assertEqual(inst["identity"]["issuer"], "https://keycloak.zentrale.svc.cluster.local:8443/realms/harbor")
        self.assertEqual(inst["identity"]["groupScheme"], "/{factory}/{stream}/{role}")
        self.assertEqual(inst["identity"]["tokenProxyPath"], "/oidc/token")
        self.assertNotIn("connect", inst)
        self.assertEqual(inst["git"]["declarationRepo"], "https://forgejo.zentrale.svc.cluster.local:8444/harbor/declarations.git")
        self.assertEqual(inst["core"]["trustDomain"], "harbor.example")
        self.assertEqual(inst["core"]["kernelAudience"], "nexus-kernel")
        self.assertEqual(inst["core"]["kernelSpiffeId"], "spiffe://harbor.example/core/kernel")
        self.assertEqual(inst["core"]["controllerSpiffeId"], "spiffe://harbor.example/workspace-controller")
        self.assertEqual(inst["core"]["gateway"]["identityTokenPath"], "/realms/harbor/protocol/openid-connect/token")
        self.assertEqual(inst["core"]["gateway"]["internalGatewayName"], "model-gateway-internal")
        self.assertEqual(inst["core"]["gateway"]["internalPort"], 9443)
        self.assertNotIn("internalAccessLogCollector", inst["core"]["gateway"])
        self.assertEqual(
            inst["core"]["usageKinds"],
            {
                "cpu": {"name": "host-cpu", "unit": "mcpu-s"},
                "memory": {"name": "host-memory", "unit": "mib-s"},
                "storage": {"name": "host-storage", "unit": "gib-h"},
                "ownNode": {"name": "host-node", "unit": "node-s"},
            },
        )

    def _render_manifest_inputs(self, manifest: dict) -> dict:
        name = manifest["metadata"]["name"]
        with tempfile.TemporaryDirectory(prefix=f"nw-inst-{name}-") as tmp:
            fake_repo = pathlib.Path(tmp)
            subprocess.run(["git", "-C", str(fake_repo), "init", "-q"], check=True)
            (fake_repo / "infra" / "installationen").mkdir(parents=True)
            shutil.copy2(REPO_DIR / "infra" / "root.hcl", fake_repo / "infra" / "root.hcl")
            shutil.copytree(REPO_DIR / "infra" / "konten", fake_repo / "infra" / "konten")
            shutil.copytree(ROOT_DIR, fake_repo / "infra" / "installation")
            (fake_repo / "infra" / "installationen" / f"{name}.yaml").write_text(
                yaml.safe_dump(manifest, sort_keys=False),
                encoding="utf-8",
            )
            return terragrunt_inputs(self.terragrunt, name, unit_dir=fake_repo / "infra" / "installation")

    def _core_enabled_inputs(self) -> dict:
        manifest = second_installation_manifest()
        manifest["spec"]["core"] = {
            "kernelReady": True,
            "kernelAudience": "nexus-kernel",
            "kernelPath": "core/kernel",
            "controllerPath": "core/workspace-controller",
            "tokenProxyPath": "/oidc/token",
            "usageKinds": {
                "cpu": {"name": "workspace-cpu", "unit": "mcpu-s"},
                "memory": {"name": "workspace-memory", "unit": "mib-s"},
                "storage": {"name": "workspace-storage", "unit": "gib-h"},
                "ownNode": {"name": "workspace-own-node", "unit": "node-s"},
            },
            "kernelChart": {
                "commit": "f029db9fb24acba94939d5f102b5b64f750a9443",
                "version": "0.2.17",
                "digest": "sha256:" + "a" * 64,
            },
            "kernelImage": {"tag": "0.2.17-f029db9", "digest": "sha256:7dc24950de5310f086519646c7d29163df42903143c5ae09e4258fd37f25d07e"},
            "signer": {"kms": True, "key": "node-1"},
        }
        return self._render_manifest_inputs(manifest)

    def test_sandboxed_bare_metal_defaults_and_explicit_families(self):
        """Bare-metal spec.knoten.sandboxed (nestedVirtualization=false) forwards default [m7i] when omitted and explicit families when set."""
        manifest = second_installation_manifest()
        manifest["spec"]["knoten"]["sandboxed"] = {"nestedVirtualization": False}
        inputs = self._render_manifest_inputs(manifest)
        rc, rendered, err = render_with_tofu(self.tofu, inputs)
        self.assertEqual(rc, 0, err)
        jv_rc, jv_out = jv_validate(self.jv, SCHEMA_FILE, rendered)
        self.assertEqual(jv_rc, 0, jv_out)
        own = yaml.safe_load(rendered)["installation"]["pools"]["own"]
        self.assertEqual(own["provisioner"], "karpenter")
        self.assertEqual(own["nodeClass"], "default")
        self.assertEqual(own["sandboxedNodeClass"], "sandboxed")
        self.assertIs(own["sandboxedNestedVirtualization"], False)
        self.assertEqual(own["sandboxedInstanceFamilies"], ["m7i"])

        manifest_with_families = second_installation_manifest()
        manifest_with_families["spec"]["knoten"]["sandboxed"] = {
            "nestedVirtualization": False,
            "instanceFamilies": ["m7i", "c7i"],
        }
        rc, rendered, err = render_with_tofu(self.tofu, self._render_manifest_inputs(manifest_with_families))
        self.assertEqual(rc, 0, err)
        jv_rc, jv_out = jv_validate(self.jv, SCHEMA_FILE, rendered)
        self.assertEqual(jv_rc, 0, jv_out)
        own = yaml.safe_load(rendered)["installation"]["pools"]["own"]
        self.assertIs(own["sandboxedNestedVirtualization"], False)
        self.assertEqual(own["sandboxedInstanceFamilies"], ["m7i", "c7i"])

    def test_sandboxed_omitted_and_default_nested_virtualization(self):
        """Absent spec.knoten.sandboxed defaults nestedVirtualization=true and omits families; declared sandboxed defaults families to [m7i]."""
        manifest_absent = second_installation_manifest()
        manifest_absent["spec"]["knoten"].pop("sandboxed", None)
        rc, rendered, err = render_with_tofu(self.tofu, self._render_manifest_inputs(manifest_absent))
        self.assertEqual(rc, 0, err)
        jv_rc, jv_out = jv_validate(self.jv, SCHEMA_FILE, rendered)
        self.assertEqual(jv_rc, 0, jv_out)
        own = yaml.safe_load(rendered)["installation"]["pools"]["own"]
        self.assertIs(own["sandboxedNestedVirtualization"], True)
        self.assertNotIn("sandboxedInstanceFamilies", own)

        manifest_families_only = second_installation_manifest()
        manifest_families_only["spec"]["knoten"]["sandboxed"] = {"instanceFamilies": ["c7i", "r7i"]}
        rc, rendered, err = render_with_tofu(self.tofu, self._render_manifest_inputs(manifest_families_only))
        self.assertEqual(rc, 0, err)
        jv_rc, jv_out = jv_validate(self.jv, SCHEMA_FILE, rendered)
        self.assertEqual(jv_rc, 0, jv_out)
        own = yaml.safe_load(rendered)["installation"]["pools"]["own"]
        self.assertIs(own["sandboxedNestedVirtualization"], True)
        self.assertEqual(own["sandboxedInstanceFamilies"], ["c7i", "r7i"])

        base_inputs = terragrunt_inputs(self.terragrunt, "nordwind")
        for sb_val in ({}, {"nestedVirtualization": None}, {"nestedVirtualization": True}, {"instanceFamilies": None}):
            rc, rendered, err = render_with_tofu(self.tofu, dict(base_inputs, sandboxed=sb_val))
            self.assertEqual(rc, 0, err)
            jv_rc, jv_out = jv_validate(self.jv, SCHEMA_FILE, rendered)
            self.assertEqual(jv_rc, 0, jv_out)
            own = yaml.safe_load(rendered)["installation"]["pools"]["own"]
            self.assertIs(own["sandboxedNestedVirtualization"], True)
            self.assertEqual(own["sandboxedInstanceFamilies"], ["m7i"])

    def test_sandboxed_empty_and_invalid_families_rejected(self):
        """Empty, malformed, duplicate, or >16 instanceFamilies entries fail closed."""
        base_inputs = terragrunt_inputs(self.terragrunt, "nordwind")

        invalid_cases = (
            [],
            ["m7i-flex"],
            ["m7i", "m7i"],
            [f"m{i}i" for i in range(1, 18)],
            ["m"],
            ["m" + "7" * 16],
            ["M7i"],
            ["m7i", None],
        )
        for bad_families in invalid_cases:
            bad_inputs = dict(base_inputs, sandboxed={"nestedVirtualization": True, "instanceFamilies": bad_families})
            rc, _, err = render_with_tofu(self.tofu, bad_inputs)
            self.assertNotEqual(rc, 0, f"expected OpenTofu validation failure for {bad_families}")
            self.assertIn("sandboxed.instanceFamilies", err)

    def test_core_enabled_installation_validates_against_schema(self):
        """Render a spec.core installation through Terragrunt + OpenTofu and validate core.* against jv."""
        inputs = self._core_enabled_inputs()
        rc, rendered, err = render_with_tofu(self.tofu, inputs)
        self.assertEqual(rc, 0, err)
        jv_rc, jv_out = jv_validate(self.jv, SCHEMA_FILE, rendered)
        self.assertEqual(jv_rc, 0, jv_out)
        self.assertNotIn("nordwind", rendered)
        inst = yaml.safe_load(rendered)["installation"]
        self.assertEqual(inst["identity"]["tokenProxyPath"], "/oidc/token")
        core = inst["core"]
        self.assertEqual(core["kernel"]["service"], "core/nexus-kernel-node")
        self.assertEqual(core["kernel"]["port"], 8443)
        self.assertEqual(core["gateway"]["service"], "core-gateway/model-gateway")
        self.assertEqual(core["gateway"]["gatewayName"], "model-gateway")
        self.assertEqual(core["gateway"]["identityBackend"], "identity-token-endpoint")
        self.assertEqual(core["gateway"]["identityTokenPath"], "/realms/suedsee/protocol/openid-connect/token")
        self.assertEqual(core["gateway"]["internalGatewayName"], "model-gateway-internal")
        self.assertEqual(core["gateway"]["internalPort"], 9443)
        self.assertEqual(core["gateway"]["internalAccessLogCollector"], "http://otel-collector.observability.svc.cluster.local:4321")
        self.assertEqual(core["gateway"]["tokenLimitService"], {"name": "gateway-ratelimit", "port": 8081, "domain": "workspace-tokens"})
        self.assertEqual(core["telemetry"]["service"], "observability/otel-collector")
        self.assertEqual(core["telemetry"]["port"], 4320)
        self.assertEqual(core["trustDomain"], "suedsee.example.org")
        self.assertEqual(core["kernelSpiffeId"], "spiffe://suedsee.example.org/core/kernel")
        self.assertEqual(core["controllerSpiffeId"], "spiffe://suedsee.example.org/core/workspace-controller")
        self.assertEqual(core["spiffeTrustBundleConfigMap"], "spire/spire-bundle")
        self.assertEqual(core["metricsQuery"], "https://mimir.observability.svc.cluster.local:9009/prometheus/api/v1/query")
        self.assertNotIn("adapters", core)

    def _w1_extended_schema(self, tmp_dir: pathlib.Path) -> pathlib.Path:
        """Return a Draft 2020-12 copy of the pinned schema extended strictly with W1 core.adapters (SPEC.md §4.2, §8.5)."""
        schema = copy.deepcopy(json.loads(SCHEMA_FILE.read_text(encoding="utf-8")))
        schema["properties"]["installation"]["properties"]["core"]["properties"]["adapters"] = {
            "type": "object",
            "additionalProperties": False,
            "required": ["adapterChart", "spiffeHelperImage", "podSecurityVersion", "declared", "nodeSelector"],
            "properties": {
                "adapterChart": {"$ref": "#/$defs/ociChartRef"},
                "spiffeHelperImage": {"$ref": "#/$defs/pinnedImageRef"},
                "podSecurityVersion": {
                    "type": "string",
                    "pattern": r"^v1\.(?:29|[3-9][0-9])$",
                },
                "declared": {
                    "type": "array",
                    "uniqueItems": True,
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["name", "port"],
                        "properties": {
                            "name": {"type": "string", "minLength": 1, "maxLength": 45, "pattern": r"^[a-z](?:[a-z0-9-]{0,43}[a-z0-9])?$"},
                            "port": {"type": "integer", "minimum": 1024, "maximum": 65535},
                        },
                    },
                },
                "nodeSelector": {"$ref": "#/$defs/k8sLabelMap"},
                "tolerations": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 8,
                    "uniqueItems": True,
                    "items": {"$ref": "#/$defs/k8sToleration"},
                },
            },
        }
        out_path = tmp_dir / "installation-w1.schema.json"
        out_path.write_text(json.dumps(schema), encoding="utf-8")
        return out_path

    def test_w1_core_adapters_render_validation_and_cross_component_parity(self):
        """Verify installation.core.adapters emission, disjoint nodeSelector, OpenTofu validation guards, exact
        1-to-1 parity with Application/kernel egress.adapters, and that model-gateway-internal never admits adapter-* (Issue #49)."""
        helm_bin = require_tool("helm")
        manifest = second_installation_manifest()
        manifest["spec"]["core"] = {
            "kernelReady": True,
            "kernelAudience": "nexus-kernel",
            "kernelPath": "core/kernel",
            "controllerPath": "core/workspace-controller",
            "tokenProxyPath": "/oidc/token",
            "usageKinds": {
                "cpu": {"name": "workspace-cpu", "unit": "mcpu-s"},
                "memory": {"name": "workspace-memory", "unit": "mib-s"},
                "storage": {"name": "workspace-storage", "unit": "gib-h"},
                "ownNode": {"name": "workspace-own-node", "unit": "node-s"},
            },
            "kernelChart": {
                "commit": "f029db9fb24acba94939d5f102b5b64f750a9443",
                "version": "0.2.17",
                "digest": "sha256:" + "a" * 64,
            },
            "kernelImage": {"tag": "0.2.17-f029db9", "digest": "sha256:7dc24950de5310f086519646c7d29163df42903143c5ae09e4258fd37f25d07e"},
            "signer": {"kms": True, "key": "node-1"},
            "adapterChart": {"version": "0.1.0", "digest": "sha256:" + "d" * 64},
            "adapters": [
                {"name": "bestand-adapter", "port": 8443},
                {"name": "rechnung-adapter", "port": 9444},
            ],
        }
        inputs = self._render_manifest_inputs(manifest)
        rc, rendered, err = render_with_tofu(self.tofu, inputs)
        self.assertEqual(rc, 0, err)
        self.assertNotIn("nordwind", rendered)

        pinned_core_props = json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))["properties"]["installation"]["properties"]["core"]["properties"]
        with tempfile.TemporaryDirectory(prefix="nw-inst-w1-") as tmp:
            tmp_path = pathlib.Path(tmp)
            if "adapters" in pinned_core_props:
                w1_schema = SCHEMA_FILE
            else:
                # Current pinned schema refuses installation.core.adapters fail-closed (matching infra/installationen/check.py
                # until the layer pin moves to nexus-workspaces#104); verify that refusal, then validate the W1 shape
                # against a local W1 fixture schema.
                jv_pin_rc, jv_pin_out = jv_validate(self.jv, SCHEMA_FILE, rendered)
                self.assertNotEqual(jv_pin_rc, 0, "expected pinned schema without core.adapters to refuse installation.core.adapters")
                self.assertIn("adapters", jv_pin_out)
                w1_schema = self._w1_extended_schema(tmp_path)
            jv_rc, jv_out = jv_validate(self.jv, w1_schema, rendered)
            self.assertEqual(jv_rc, 0, jv_out)

            inst = yaml.safe_load(rendered)["installation"]
            adapters_cfg = inst["core"]["adapters"]
            self.assertEqual(
                adapters_cfg["adapterChart"],
                "oci://999988887777.dkr.ecr.eu-central-1.amazonaws.com/spiegel/nexus-workspaces/charts/adapter:0.1.0@sha256:" + "d" * 64,
            )
            self.assertEqual(
                adapters_cfg["spiffeHelperImage"],
                "999988887777.dkr.ecr.eu-central-1.amazonaws.com/spiegel/ghcr.io/spiffe/spiffe-helper:0.12.3@sha256:58f28329f6be32ab5a80248931845157d858f0aebdf7e462217a43f019e3452f",
            )
            self.assertEqual(adapters_cfg["podSecurityVersion"], "v1.36")
            self.assertEqual(adapters_cfg["declared"], manifest["spec"]["core"]["adapters"])
            self.assertEqual(adapters_cfg["nodeSelector"], {"eks.amazonaws.com/nodegroup": "system-ondemand"})
            self.assertNotEqual(adapters_cfg["nodeSelector"], inst["pools"]["shared"]["nodeSelector"])
            self.assertNotEqual(adapters_cfg["nodeSelector"], inst["pools"]["controlPlane"]["nodeSelector"])
            self.assertNotIn(f"{inst['labelPrefix']}/pool", adapters_cfg["nodeSelector"])

            # Cross-component parity: render host chart from the EXACT same manifest and prove 1-to-1 parity.
            manifest_file = tmp_path / "suedsee.yaml"
            manifest_file.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
            host_vals = yaml.safe_load((REPO_DIR / "infra/host/chart/ci/nordwind-values.yaml").read_text(encoding="utf-8"))
            core_vals = yaml.safe_load((REPO_DIR / "infra/host/chart/ci/core-values.yaml").read_text(encoding="utf-8"))
            host_vals["derived"]["registry"] = "999988887777.dkr.ecr.eu-central-1.amazonaws.com"
            host_vals["rueck"].update(core_vals["rueck"])
            host_vals_file = tmp_path / "host-values.yaml"
            host_vals_file.write_text(yaml.safe_dump(host_vals, sort_keys=False), encoding="utf-8")
            helm_proc = subprocess.run(
                [
                    helm_bin, "template", "t", "--namespace", "argocd",
                    str(REPO_DIR / "infra/host/chart"),
                    "-f", str(manifest_file),
                    "-f", str(host_vals_file),
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            host_docs = {
                (d["kind"], d["metadata"].get("namespace"), d["metadata"]["name"]): d
                for d in yaml.safe_load_all(helm_proc.stdout)
                if isinstance(d, dict) and d.get("kind")
            }
            kernel_egress_adapters = host_docs[("Application", "argocd", "kernel")]["spec"]["sources"][1]["helm"]["valuesObject"]["egress"]["adapters"]
            egress_declared = [
                {
                    "name": r["to"][0]["namespaceSelector"]["matchLabels"][f"{inst['labelPrefix']}/adapter"],
                    "port": r["ports"][0]["port"],
                }
                for r in kernel_egress_adapters[1:]
            ]
            self.assertEqual(egress_declared, adapters_cfg["declared"])
            gw_from = host_docs[("NetworkPolicy", "core-gateway", "model-gateway-internal")]["spec"]["ingress"][0]["from"]
            self.assertEqual(len(gw_from), 1)
            self.assertEqual(gw_from[0]["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"], "core")
            self.assertNotIn("adapter-", yaml.safe_dump(gw_from))

            # Empty adapters with adapterChart set emits declared: [] cleanly, and explicit null system_selector
            # falls back safely to the default system-ondemand selector (nullable = false).
            empty_manifest = copy.deepcopy(manifest)
            empty_manifest["spec"]["core"]["adapters"] = []
            empty_inputs = self._render_manifest_inputs(empty_manifest)
            empty_inputs["system_selector"] = None
            rc_e, rendered_e, err_e = render_with_tofu(self.tofu, empty_inputs)
            self.assertEqual(rc_e, 0, err_e)
            jv_e_rc, jv_e_out = jv_validate(self.jv, w1_schema, rendered_e)
            self.assertEqual(jv_e_rc, 0, jv_e_out)
            empty_adapters_cfg = yaml.safe_load(rendered_e)["installation"]["core"]["adapters"]
            self.assertEqual(empty_adapters_cfg["declared"], [])
            self.assertEqual(empty_adapters_cfg["nodeSelector"], {"eks.amazonaws.com/nodegroup": "system-ondemand"})

            # M1 + MF-2 regression guard: mixing a plain {name, port} adapter with a kind: schema-pg-rds adapter (carrying rds)
            # renders cleanly through Terragrunt + OpenTofu without coalesce() heterogeneous-tuple failure, forwards
            # declared[].kind when the pinned layer schema defines it, and omits kind cleanly against pre-kind schemas.
            mixed_manifest = copy.deepcopy(manifest)
            mixed_manifest["spec"]["core"]["adapters"] = [
                {"name": "bestand-adapter", "port": 8443},
                {
                    "name": "enterprise-store",
                    "port": 9444,
                    "kind": "schema-pg-rds",
                    "rds": {
                        "ready": False,
                        "image": {"tag": "0.1.0-abc1234", "digest": "sha256:" + "e" * 64},
                        "schemaConfigMap": "enterprise-schema-bundle",
                        "catalogConfigMap": "enterprise-catalog-bundle",
                    },
                },
            ]
            mixed_inputs = self._render_manifest_inputs(mixed_manifest)
            rc_m, rendered_m, err_m = render_with_tofu(self.tofu, mixed_inputs)
            self.assertEqual(rc_m, 0, err_m)
            jv_m_rc, jv_m_out = jv_validate(self.jv, w1_schema, rendered_m)
            self.assertEqual(jv_m_rc, 0, jv_m_out)
            self.assertEqual(
                yaml.safe_load(rendered_m)["installation"]["core"]["adapters"]["declared"],
                [
                    {"name": "bestand-adapter", "port": 8443},
                    {"name": "enterprise-store", "port": 9444, "kind": "schema-pg-rds"},
                ],
            )
            pre_kind_schema_doc = copy.deepcopy(json.loads(SCHEMA_FILE.read_text(encoding="utf-8")))
            pre_kind_schema_doc["$defs"]["coreAdapterDeclared"]["properties"].pop("kind", None)
            pre_kind_schema = tmp_path / "installation-pre-adapter-kind.schema.json"
            pre_kind_schema.write_text(json.dumps(pre_kind_schema_doc), encoding="utf-8")
            rc_pk, rendered_pk, err_pk = render_with_tofu(self.tofu, dict(mixed_inputs, schema_path=str(pre_kind_schema)))
            self.assertEqual(rc_pk, 0, err_pk)
            jv_pk_rc, jv_pk_out = jv_validate(self.jv, pre_kind_schema, rendered_pk)
            self.assertEqual(jv_pk_rc, 0, jv_pk_out)
            self.assertEqual(
                yaml.safe_load(rendered_pk)["installation"]["core"]["adapters"]["declared"],
                [
                    {"name": "bestand-adapter", "port": 8443},
                    {"name": "enterprise-store", "port": 9444},
                ],
            )

        # Negative OpenTofu variable validation guards.
        bad_cases = (
            ("missing-adapter-chart", lambda inp: inp["core"].update(adapterChart=None), "core.adapters"),
            ("zero-adapter-chart-digest", lambda inp: inp["core"].update(adapterChart={"version": "0.1.0", "digest": "sha256:" + "0" * 64}), "core.adapters"),
            ("invalid-adapter-kind", lambda inp: inp["core"].update(adapters=[{"name": "bestand-adapter", "port": 8443, "kind": "bogus"}]), "core.adapters"),
            ("dup-adapter-name", lambda inp: inp["core"].update(adapters=[{"name": "bestand-adapter", "port": 8443}, {"name": "bestand-adapter", "port": 9444}]), "core.adapters"),
            ("low-port", lambda inp: inp["core"].update(adapters=[{"name": "bestand-adapter", "port": 443}]), "core.adapters"),
            ("float-port", lambda inp: inp["core"].update(adapters=[{"name": "bestand-adapter", "port": 8443.5}]), "core.adapters"),
            ("null-port", lambda inp: inp["core"].update(adapters=[{"name": "bestand-adapter", "port": None}]), "core.adapters"),
            ("reserved-name", lambda inp: inp["core"].update(adapters=[{"name": "kube-system", "port": 8443}]), "core.adapters"),
            ("stream-collision", lambda inp: inp["core"].update(adapters=[{"name": "versand", "port": 8443}]), "core.adapters"),
            ("empty-system-selector", lambda inp: inp.update(system_selector={}), "system_selector"),
            ("overlap-shared-selector", lambda inp: inp.update(system_selector={"ws.suedsee.example.org/pool": "shared"}), "system_selector"),
            ("overlap-control-plane-selector", lambda inp: inp.update(system_selector={"ws.suedsee.example.org/pool": "steuerung"}), "system_selector"),
            ("overlap-own-pool-stream-selector", lambda inp: inp.update(system_selector={"ws.suedsee.example.org/pool": "versand"}), "system_selector"),
        )
        for label, mutate, expected in bad_cases:
            bad_inputs = copy.deepcopy(inputs)
            mutate(bad_inputs)
            rc_b, _, err_b = render_with_tofu(self.tofu, bad_inputs)
            self.assertNotEqual(rc_b, 0, f"expected OpenTofu validation failure for {label}")
            self.assertIn(expected, err_b, f"{label}: missing {expected!r} in {err_b}")

    def test_non_stream_schedulers_render_disjoint_node_selector_and_parity(self):
        """Verify installation.core.{schedulerRuntime,schedulers} and schema-gated core.gateway internal gateway
        fields, mathematical nodeSelector disjointness against pools.{shared,controlPlane}, fixed old-schema refusal,
        and OpenTofu validation guards (NIAC-2 / C2+C3, Issue #120)."""
        pin7 = json.loads(PIN_FILE.read_text(encoding="utf-8"))["commit"][:7]
        manifest = second_installation_manifest()
        manifest["spec"]["core"] = {
            "kernelReady": True,
            "kernelAudience": "nexus-kernel",
            "kernelPath": "core/kernel",
            "controllerPath": "core/workspace-controller",
            "tokenProxyPath": "/oidc/token",
            "models": {"maxRequestBytes": 2097152},
            "usageKinds": {
                "cpu": {"name": "workspace-cpu", "unit": "mcpu-s"},
                "memory": {"name": "workspace-memory", "unit": "mib-s"},
                "storage": {"name": "workspace-storage", "unit": "gib-h"},
                "ownNode": {"name": "workspace-own-node", "unit": "node-s"},
            },
            "kernelChart": {
                "commit": "f029db9fb24acba94939d5f102b5b64f750a9443",
                "version": "0.2.17",
                "digest": "sha256:" + "a" * 64,
            },
            "kernelImage": {"tag": "0.2.17-f029db9", "digest": "sha256:7dc24950de5310f086519646c7d29163df42903143c5ae09e4258fd37f25d07e"},
            "signer": {"kms": True, "key": "node-1"},
            "adapterChart": {"version": f"0.1.0-{pin7}", "digest": "sha256:" + "d" * 64},
            "adapters": [{"name": "enterprise-store", "port": 8443}],
            "schedulerChart": {"version": f"0.1.0-{pin7}", "digest": "sha256:" + "c" * 64},
            "schedulers": [
                {
                    "name": "schedule-ticker",
                    "lifecycle": "active",
                    "bindings": ["tick-binding"],
                    "startCapabilities": ["tick-cap"],
                    "adapters": [{"name": "enterprise-store", "port": 8443}],
                }
            ],
        }
        inputs = self._render_manifest_inputs(manifest)

        with tempfile.TemporaryDirectory(prefix="nw-inst-sched-") as tmp:
            tmp_path = pathlib.Path(tmp)
            # Explicit fixed pre-scheduler/pre-internal-gateway schema fixture (independent of live PIN.json bumps).
            old_schema_doc = copy.deepcopy(json.loads(SCHEMA_FILE.read_text(encoding="utf-8")))
            old_core_props = old_schema_doc["properties"]["installation"]["properties"]["core"]["properties"]
            old_core_props.pop("schedulerRuntime", None)
            old_core_props.pop("schedulers", None)
            old_gw_props = old_schema_doc["$defs"]["coreGatewayEndpoint"]["properties"]
            for k in ("internalGatewayName", "internalPort", "internalMaxRequestBytes", "internalAccessLogCollector"):
                old_gw_props.pop(k, None)
            old_schema = tmp_path / "installation-pre-schedulers.schema.json"
            old_schema.write_text(json.dumps(old_schema_doc), encoding="utf-8")

            # Against pre-scheduler schema: internalGatewayName is NOT emitted (zero drift), while schedulers are refused by jv.
            rc_old, rendered_old, err_old = render_with_tofu(self.tofu, dict(inputs, schema_path=str(old_schema)))
            self.assertEqual(rc_old, 0, err_old)
            self.assertNotIn("nordwind", rendered_old)
            old_inst = yaml.safe_load(rendered_old)["installation"]
            self.assertNotIn("internalGatewayName", old_inst["core"]["gateway"])
            self.assertNotIn("internalPort", old_inst["core"]["gateway"])
            jv_pin_rc, jv_pin_out = jv_validate(self.jv, old_schema, rendered_old)
            self.assertNotEqual(jv_pin_rc, 0)
            self.assertIn("scheduler", jv_pin_out)

            # Against live pinned schema (SCHEMA_FILE): emits internalGatewayName/internalPort/
            # internalMaxRequestBytes/internalAccessLogCollector alongside schedulerRuntime + schedulers and validates cleanly with jv.
            rc, rendered, err = render_with_tofu(self.tofu, inputs)
            self.assertEqual(rc, 0, err)
            jv_rc, jv_out = jv_validate(self.jv, SCHEMA_FILE, rendered)
            self.assertEqual(jv_rc, 0, jv_out)

            inst = yaml.safe_load(rendered)["installation"]
            gw = inst["core"]["gateway"]
            self.assertEqual(gw["internalGatewayName"], "model-gateway-internal")
            self.assertEqual(gw["internalPort"], 9443)
            self.assertEqual(gw["internalMaxRequestBytes"], 2097152)
            self.assertEqual(gw["internalAccessLogCollector"], "http://otel-collector.observability.svc.cluster.local:4321")

            # Without spec.kosten (kosten_enabled=False), internalAccessLogCollector is omitted; >8MiB maxRequestBytes caps at 8MiB.
            no_cost_inputs = copy.deepcopy(inputs)
            no_cost_inputs["kosten_enabled"] = False
            no_cost_inputs["core"]["maxRequestBytes"] = 16777216
            rc_nc, rendered_nc, err_nc = render_with_tofu(self.tofu, no_cost_inputs)
            self.assertEqual(rc_nc, 0, err_nc)
            jv_nc_rc, jv_nc_out = jv_validate(self.jv, SCHEMA_FILE, rendered_nc)
            self.assertEqual(jv_nc_rc, 0, jv_nc_out)
            gw_nc = yaml.safe_load(rendered_nc)["installation"]["core"]["gateway"]
            self.assertEqual(gw_nc["internalMaxRequestBytes"], 8388608)
            self.assertNotIn("internalAccessLogCollector", gw_nc)

            rt = inst["core"]["schedulerRuntime"]
            self.assertEqual(
                rt["schedulerChart"],
                f"oci://999988887777.dkr.ecr.eu-central-1.amazonaws.com/spiegel/nexus-workspaces/charts/scheduler:0.1.0-{pin7}@sha256:" + "c" * 64,
            )
            self.assertEqual(rt["podSecurityVersion"], "v1.36")
            self.assertEqual(rt["nodeSelector"], {"eks.amazonaws.com/nodegroup": "system-ondemand"})
            self.assertNotEqual(rt["nodeSelector"], inst["pools"]["shared"]["nodeSelector"])
            self.assertNotEqual(rt["nodeSelector"], inst["pools"]["controlPlane"]["nodeSelector"])
            self.assertNotIn(f"{inst['labelPrefix']}/pool", rt["nodeSelector"])
            self.assertEqual(inst["core"]["schedulers"], manifest["spec"]["core"]["schedulers"])

            # Verify readBindings + projectCapabilities forwarding gated on $defs.coreScheduler.properties:
            # omitted cleanly when schema lacks them, emitted & schema-validated once defined.
            proj_manifest = copy.deepcopy(manifest)
            proj_manifest["spec"]["core"]["schedulers"][0]["readBindings"] = ["read-a"]
            proj_manifest["spec"]["core"]["schedulers"][0]["projectCapabilities"] = ["proj-a", "proj-b"]
            proj_inputs = self._render_manifest_inputs(proj_manifest)

            pre_proj_schema_doc = copy.deepcopy(json.loads(SCHEMA_FILE.read_text(encoding="utf-8")))
            sched_props = pre_proj_schema_doc.get("$defs", {}).get("coreScheduler", {}).get("properties", {})
            sched_props.pop("readBindings", None)
            sched_props.pop("projectCapabilities", None)
            pre_proj_schema = tmp_path / "installation-pre-proj-caps.schema.json"
            pre_proj_schema.write_text(json.dumps(pre_proj_schema_doc), encoding="utf-8")
            rc_pp, rendered_pp, err_pp = render_with_tofu(self.tofu, dict(proj_inputs, schema_path=str(pre_proj_schema)))
            self.assertEqual(rc_pp, 0, err_pp)
            jv_pp_rc, jv_pp_out = jv_validate(self.jv, pre_proj_schema, rendered_pp)
            self.assertEqual(jv_pp_rc, 0, jv_pp_out)
            pp_sched = yaml.safe_load(rendered_pp)["installation"]["core"]["schedulers"][0]
            self.assertNotIn("readBindings", pp_sched)
            self.assertNotIn("projectCapabilities", pp_sched)

            post_proj_schema_doc = copy.deepcopy(json.loads(SCHEMA_FILE.read_text(encoding="utf-8")))
            post_sched_props = post_proj_schema_doc["$defs"]["coreScheduler"]["properties"]
            post_sched_props["readBindings"] = {"type": "array", "maxItems": 16, "uniqueItems": True, "items": {"$ref": "#/$defs/dnsLabel"}}
            post_sched_props["projectCapabilities"] = {"type": "array", "maxItems": 16, "uniqueItems": True, "items": {"$ref": "#/$defs/dnsLabel"}}
            post_proj_schema = tmp_path / "installation-post-proj-caps.schema.json"
            post_proj_schema.write_text(json.dumps(post_proj_schema_doc), encoding="utf-8")
            rc_po, rendered_po, err_po = render_with_tofu(self.tofu, dict(proj_inputs, schema_path=str(post_proj_schema)))
            self.assertEqual(rc_po, 0, err_po)
            jv_po_rc, jv_po_out = jv_validate(self.jv, post_proj_schema, rendered_po)
            self.assertEqual(jv_po_rc, 0, jv_po_out)
            po_sched = yaml.safe_load(rendered_po)["installation"]["core"]["schedulers"][0]
            self.assertEqual(po_sched["readBindings"], ["read-a"])
            self.assertEqual(po_sched["projectCapabilities"], ["proj-a", "proj-b"])

            # SF2: unreadable or corrupt schema_path must fail loudly (never silently swallow JSON decode errors).
            bad_schema = tmp_path / "corrupt.schema.json"
            bad_schema.write_text("{not-json", encoding="utf-8")
            rc_bad_schema, _, err_bad_schema = render_with_tofu(self.tofu, dict(inputs, schema_path=str(bad_schema)))
            self.assertNotEqual(rc_bad_schema, 0, "expected OpenTofu failure on corrupt schema_path JSON")
            self.assertIn("jsondecode", err_bad_schema)

        # Negative OpenTofu variable validation guards for core.schedulers and workspaces.dataClasses.
        for label, mutate, expected in (
            ("missing-scheduler-chart", lambda inp: inp["core"].update(schedulerChart=None), "core.schedulers"),
            ("zero-scheduler-chart-digest", lambda inp: inp["core"].update(schedulerChart={"version": "0.1.0", "digest": "sha256:" + "0" * 64}), "core.schedulers"),
            ("dup-scheduler-name", lambda inp: inp["core"]["schedulers"].append(copy.deepcopy(inp["core"]["schedulers"][0])), "core.schedulers"),
            ("undeclared-adapter", lambda inp: inp["core"]["schedulers"][0].update(adapters=[{"name": "ghost", "port": 8443}]), "core.schedulers"),
            ("mismatched-adapter-port", lambda inp: inp["core"]["schedulers"][0].update(adapters=[{"name": "enterprise-store", "port": 9999}]), "core.schedulers"),
            ("adapter-name-collision", lambda inp: inp["core"]["schedulers"][0].update(name="enterprise-store"), "core.schedulers"),
            ("stream-name-collision", lambda inp: inp["core"]["schedulers"][0].update(name="versand"), "core.schedulers"),
            ("invalid-lifecycle", lambda inp: inp["core"]["schedulers"][0].update(lifecycle="paused"), "core.schedulers"),
            ("too-many-schedulers", lambda inp: inp["core"].update(schedulers=[{"name": f"sched-{i:02d}", "lifecycle": "active", "bindings": ["b1"], "startCapabilities": ["c1"], "adapters": [{"name": "enterprise-store", "port": 8443}]} for i in range(33)]), "core.schedulers"),
            ("too-many-bindings", lambda inp: inp["core"]["schedulers"][0].update(bindings=[f"b-{i}" for i in range(17)]), "core.schedulers"),
            ("too-many-read-bindings", lambda inp: inp["core"]["schedulers"][0].update(readBindings=[f"rb-{i}" for i in range(17)]), "core.schedulers"),
            ("dup-read-bindings", lambda inp: inp["core"]["schedulers"][0].update(readBindings=["rb-1", "rb-1"]), "core.schedulers"),
            ("too-many-start-caps", lambda inp: inp["core"]["schedulers"][0].update(startCapabilities=[f"c-{i}" for i in range(17)]), "core.schedulers"),
            ("too-many-project-caps", lambda inp: inp["core"]["schedulers"][0].update(projectCapabilities=[f"p-{i}" for i in range(17)]), "core.schedulers"),
            ("dup-project-caps", lambda inp: inp["core"]["schedulers"][0].update(projectCapabilities=["p-1", "p-1"]), "core.schedulers"),
            ("too-many-data-classes", lambda inp: inp["workspaces"].update(dataClasses=["open"] + [f"cls-{i}" for i in range(32)]), "workspaces.dataClasses"),
        ):
            bad_inputs = copy.deepcopy(inputs)
            mutate(bad_inputs)
            rc_b, _, err_b = render_with_tofu(self.tofu, bad_inputs)
            self.assertNotEqual(rc_b, 0, f"expected OpenTofu validation failure for {label}")
            self.assertIn(expected, err_b, f"{label}: missing {expected!r} in {err_b}")

    def test_negative_removed_core_key_fails_naming_key(self):
        main_tf = (ROOT_DIR / "main.tf").read_text(encoding="utf-8")
        mutated = re.sub(r'(?m)^\s*metricsQuery\s*=.*\n', "", main_tf)
        self.assertNotEqual(main_tf, mutated)
        inputs = self._core_enabled_inputs()
        rc, broken_yaml, err = render_with_tofu(self.tofu, inputs, main_tf_override=mutated)
        self.assertEqual(rc, 0, err)
        jv_rc, jv_out = jv_validate(self.jv, SCHEMA_FILE, broken_yaml)
        self.assertNotEqual(jv_rc, 0, "expected jv validation failure when core.metricsQuery is removed")
        self.assertIn("metricsQuery", jv_out)

    def test_second_installation_through_unit_without_example_names(self):
        """Render a disjoint second installation manifest through the real Terragrunt unit and OpenTofu."""
        inputs = self._render_manifest_inputs(second_installation_manifest())

        rc, rendered, err = render_with_tofu(self.tofu, inputs)
        self.assertEqual(rc, 0, err)
        jv_rc, jv_out = jv_validate(self.jv, SCHEMA_FILE, rendered)
        self.assertEqual(jv_rc, 0, jv_out)
        self.assertNotIn("nordwind", rendered)
        inst = yaml.safe_load(rendered)["installation"]
        self.assertEqual(inst["registry"]["url"], "oci://999988887777.dkr.ecr.eu-central-1.amazonaws.com/spiegel")
        self.assertEqual(inst["entry"]["appDomain"], "apps.suedsee.example")
        self.assertEqual(sorted(inst["rings"].keys()), ["0", "1"])
        self.assertEqual(inst["runtimes"]["allowed"], ["runc", "kata-clh-runtime-rs"])
        self.assertEqual(len(inst["declassifications"]), 1)
        self.assertEqual(
            inst["connect"],
            {
                "clientId": "suedsee-connect",
                "hostname": "portal.streams.suedsee.internal",
                "entryPort": 8443,
                "rightsFile": "enterprise/hafen.yaml",
            },
        )
        self.assertEqual(
            inst["pools"]["controlPlane"]["tolerations"],
            [{"key": "ws.suedsee.example.org/pool", "operator": "Equal", "value": "steuerung", "effect": "NoSchedule"}],
        )

    def test_budgets_configuration_renders_and_validates_against_pinned_schema(self):
        """Optional spec.workspaces.budgets emits installation.budgets cleanly and passes pinned layer schema."""
        manifest_min = second_installation_manifest()
        manifest_min["spec"]["workspaces"]["budgets"] = {"required": True}
        rc, rendered, err = render_with_tofu(self.tofu, self._render_manifest_inputs(manifest_min))
        self.assertEqual(rc, 0, err)
        jv_rc, jv_out = jv_validate(self.jv, SCHEMA_FILE, rendered)
        self.assertEqual(jv_rc, 0, jv_out)
        self.assertEqual(yaml.safe_load(rendered)["installation"]["budgets"], {"required": True})

        manifest_full = second_installation_manifest()
        manifest_full["spec"]["workspaces"]["budgets"] = {
            "required": False,
            "spendConfigMap": {"namespace": "kosten", "name": "workspace-epic-spend"},
        }
        rc, rendered, err = render_with_tofu(self.tofu, self._render_manifest_inputs(manifest_full))
        self.assertEqual(rc, 0, err)
        jv_rc, jv_out = jv_validate(self.jv, SCHEMA_FILE, rendered)
        self.assertEqual(jv_rc, 0, jv_out)
        self.assertEqual(
            yaml.safe_load(rendered)["installation"]["budgets"],
            {"required": False, "spendConfigMap": {"namespace": "kosten", "name": "workspace-epic-spend"}},
        )

    def test_components_normen_emits_connect_components_and_validates_against_pinned_schema(self):
        """Issue #153: spec.components.normen emits installation.connect.components[] strictly when ready=true with Connect + appDomain."""
        # Omitted -> zero drift (connect.components absent).
        manifest_off = second_installation_manifest()
        manifest_off["spec"]["eintritt"]["appDomain"] = "apps.suedsee.internal"
        rc, rendered_off, err = render_with_tofu(self.tofu, self._render_manifest_inputs(manifest_off))
        self.assertEqual(rc, 0, err)
        jv_rc, jv_out = jv_validate(self.jv, SCHEMA_FILE, rendered_off)
        self.assertEqual(jv_rc, 0, jv_out)
        self.assertNotIn("components", yaml.safe_load(rendered_off)["installation"]["connect"])

        # M3: ready=false (or omitted) must NOT publish a dead Connect Portal link.
        manifest_not_ready = second_installation_manifest()
        manifest_not_ready["spec"]["eintritt"]["appDomain"] = "apps.suedsee.internal"
        manifest_not_ready["spec"]["components"] = {
            "normen": {
                "ready": False,
                "stream": "versand",
                "werkbankNamespace": "werkbank",
                "chart": {"version": "0.1.0-abc1234", "digest": "sha256:" + "b" * 64},
                "images": {"api": {"tag": "0.1.0-abc1234", "digest": "sha256:" + "c" * 64}},
            }
        }
        rc, rendered_nr, err = render_with_tofu(self.tofu, self._render_manifest_inputs(manifest_not_ready))
        self.assertEqual(rc, 0, err)
        jv_rc, jv_out = jv_validate(self.jv, SCHEMA_FILE, rendered_nr)
        self.assertEqual(jv_rc, 0, jv_out)
        self.assertNotIn("components", yaml.safe_load(rendered_nr)["installation"]["connect"])

        # Enabled (ready=true) with default connectComponent metadata (uses connect.entryPort=8443 from second_installation_manifest).
        manifest_on = second_installation_manifest()
        manifest_on["spec"]["eintritt"]["appDomain"] = "apps.suedsee.internal"
        manifest_on["spec"]["components"] = {
            "normen": {
                "ready": True,
                "stream": "versand",
                "werkbankNamespace": "werkbank",
                "chart": {"version": "0.1.0-abc1234", "digest": "sha256:" + "b" * 64},
                "images": {"api": {"tag": "0.1.0-abc1234", "digest": "sha256:" + "c" * 64}},
            }
        }
        rc, rendered_on, err = render_with_tofu(self.tofu, self._render_manifest_inputs(manifest_on))
        self.assertEqual(rc, 0, err)
        jv_rc, jv_out = jv_validate(self.jv, SCHEMA_FILE, rendered_on)
        self.assertEqual(jv_rc, 0, jv_out)
        self.assertEqual(
            yaml.safe_load(rendered_on)["installation"]["connect"]["components"],
            [
                {
                    "id": "normen",
                    "label": "Normen",
                    "url": "https://versand.apps.suedsee.internal:8443/normen",
                    "description": "Norm-Katalog und effektive Normen-Linse",
                    "category": "Governance",
                }
            ],
        )

        # L5: connect.entryPort unset omits port suffix (canonical 443).
        manifest_no_port = second_installation_manifest()
        manifest_no_port["spec"]["eintritt"]["appDomain"] = "apps.suedsee.internal"
        manifest_no_port["spec"]["workspaces"]["connect"].pop("entryPort", None)
        manifest_no_port["spec"]["components"] = {
            "normen": {
                "ready": True,
                "stream": "versand",
                "werkbankNamespace": "werkbank",
                "chart": {"version": "0.1.0-abc1234", "digest": "sha256:" + "b" * 64},
                "images": {"api": {"tag": "0.1.0-abc1234", "digest": "sha256:" + "c" * 64}},
            }
        }
        rc, rendered_np, err = render_with_tofu(self.tofu, self._render_manifest_inputs(manifest_no_port))
        self.assertEqual(rc, 0, err)
        jv_rc, jv_out = jv_validate(self.jv, SCHEMA_FILE, rendered_np)
        self.assertEqual(jv_rc, 0, jv_out)
        self.assertEqual(
            yaml.safe_load(rendered_np)["installation"]["connect"]["components"][0]["url"],
            "https://versand.apps.suedsee.internal/normen",
        )

        # Explicit overrides + port 443 omits :443 suffix.
        manifest_custom = second_installation_manifest()
        manifest_custom["spec"]["eintritt"]["appDomain"] = "apps.suedsee.internal"
        manifest_custom["spec"]["workspaces"]["connect"]["entryPort"] = 443
        manifest_custom["spec"]["components"] = {
            "normen": {
                "ready": True,
                "stream": "versand",
                "werkbankNamespace": "werkbank",
                "chart": {"version": "0.1.0-abc1234", "digest": "sha256:" + "b" * 64},
                "images": {"api": {"tag": "0.1.0-abc1234", "digest": "sha256:" + "c" * 64}},
                "connectComponent": {
                    "enabled": True,
                    "id": "regelwerk",
                    "label": "Regelwerk-Linse",
                    "description": "Effective norms and rules catalog",
                    "category": "Compliance",
                    "path": "/normen/katalog",
                },
            }
        }
        rc, rendered_custom, err = render_with_tofu(self.tofu, self._render_manifest_inputs(manifest_custom))
        self.assertEqual(rc, 0, err)
        jv_rc, jv_out = jv_validate(self.jv, SCHEMA_FILE, rendered_custom)
        self.assertEqual(jv_rc, 0, jv_out)
        self.assertEqual(
            yaml.safe_load(rendered_custom)["installation"]["connect"]["components"],
            [
                {
                    "id": "regelwerk",
                    "label": "Regelwerk-Linse",
                    "url": "https://versand.apps.suedsee.internal/normen/katalog",
                    "description": "Effective norms and rules catalog",
                    "category": "Compliance",
                }
            ],
        )

        # connectComponent.enabled: false omits components completely even when ready=true.
        manifest_disabled = second_installation_manifest()
        manifest_disabled["spec"]["eintritt"]["appDomain"] = "apps.suedsee.internal"
        manifest_disabled["spec"]["components"] = {
            "normen": {
                "ready": True,
                "stream": "versand",
                "werkbankNamespace": "werkbank",
                "chart": {"version": "0.1.0-abc1234", "digest": "sha256:" + "b" * 64},
                "images": {"api": {"tag": "0.1.0-abc1234", "digest": "sha256:" + "c" * 64}},
                "connectComponent": {"enabled": False},
            }
        }
        rc, rendered_dis, err = render_with_tofu(self.tofu, self._render_manifest_inputs(manifest_disabled))
        self.assertEqual(rc, 0, err)
        jv_rc, jv_out = jv_validate(self.jv, SCHEMA_FILE, rendered_dis)
        self.assertEqual(jv_rc, 0, jv_out)
        self.assertNotIn("components", yaml.safe_load(rendered_dis)["installation"]["connect"])

        # Option A hostServices (nexus-workspaces@16031f2, Issue #153): emitted strictly when spec.core + ready=true,
        # omitted when ready=false, and validates against pinned installation.schema.json.
        core_base = second_installation_manifest()
        core_base["spec"]["eintritt"]["appDomain"] = "apps.suedsee.internal"
        core_base["spec"]["core"] = {
            "kernelReady": True,
            "kernelAudience": "nexus-kernel",
            "kernelPath": "core/kernel",
            "controllerPath": "core/workspace-controller",
            "tokenProxyPath": "/oidc/token",
            "usageKinds": {
                "cpu": {"name": "workspace-cpu", "unit": "mcpu-s"},
                "memory": {"name": "workspace-memory", "unit": "mib-s"},
                "storage": {"name": "workspace-storage", "unit": "gib-h"},
                "ownNode": {"name": "workspace-own-node", "unit": "node-s"},
            },
            "kernelChart": {
                "commit": "f029db9fb24acba94939d5f102b5b64f750a9443",
                "version": "0.2.17",
                "digest": "sha256:" + "a" * 64,
            },
            "kernelImage": {"tag": "0.2.17-f029db9", "digest": "sha256:7dc24950de5310f086519646c7d29163df42903143c5ae09e4258fd37f25d07e"},
            "signer": {"kms": True, "key": "node-1"},
        }
        core_base["spec"]["components"] = {
            "normen": {
                "ready": False,
                "stream": "versand",
                "werkbankNamespace": "werkbank",
                "chart": {"version": "0.1.0-b3e066f", "digest": "sha256:" + "b" * 64},
                "images": {"api": {"tag": "0.1.0-b3e066f", "digest": "sha256:" + "c" * 64}},
            }
        }
        rc, rendered_hs_off, err = render_with_tofu(self.tofu, self._render_manifest_inputs(core_base))
        self.assertEqual(rc, 0, err)
        jv_rc, jv_out = jv_validate(self.jv, SCHEMA_FILE, rendered_hs_off)
        self.assertEqual(jv_rc, 0, jv_out)
        self.assertNotIn("hostServices", yaml.safe_load(rendered_hs_off)["installation"]["core"])

        core_base["spec"]["components"]["normen"]["ready"] = True
        rc, rendered_hs_on, err = render_with_tofu(self.tofu, self._render_manifest_inputs(core_base))
        self.assertEqual(rc, 0, err)
        jv_rc, jv_out = jv_validate(self.jv, SCHEMA_FILE, rendered_hs_on)
        self.assertEqual(jv_rc, 0, jv_out)
        self.assertEqual(
            yaml.safe_load(rendered_hs_on)["installation"]["core"]["hostServices"],
            [
                {
                    "alias": "normen-api",
                    "service": "rule-store/normen-api",
                    "port": 8443,
                    "podLabels": {
                        "app.kubernetes.io/name": "normen-api",
                        "app.kubernetes.io/instance": "normen",
                    },
                    "streams": ["versand"],
                    "workloadNamespace": "werkbank",
                    "audience": "nexus-normen-api",
                }
            ],
        )

        # kosten-api hostService alone (no audience field, strict SPIFFE mTLS): emitted when spec.kosten.api.enabled=true.
        kosten_only = copy.deepcopy(core_base)
        kosten_only["spec"].pop("components", None)
        kosten_only["spec"]["kosten"] = {
            "abbild": "sha256:" + "5" * 64,
            "zeitplan": "15 6 * * *",
            "api": {"enabled": False, "stream": "versand", "werkbankNamespace": "default", "replicas": 1},
        }
        rc, rendered_ka_off, err = render_with_tofu(self.tofu, self._render_manifest_inputs(kosten_only))
        self.assertEqual(rc, 0, err)
        jv_rc, jv_out = jv_validate(self.jv, SCHEMA_FILE, rendered_ka_off)
        self.assertEqual(jv_rc, 0, jv_out)
        self.assertNotIn("hostServices", yaml.safe_load(rendered_ka_off)["installation"]["core"])

        kosten_only["spec"]["kosten"]["api"]["enabled"] = True
        rc, rendered_ka_on, err = render_with_tofu(self.tofu, self._render_manifest_inputs(kosten_only))
        self.assertEqual(rc, 0, err)
        jv_rc, jv_out = jv_validate(self.jv, SCHEMA_FILE, rendered_ka_on)
        self.assertEqual(jv_rc, 0, jv_out)
        self.assertEqual(
            yaml.safe_load(rendered_ka_on)["installation"]["core"]["hostServices"],
            [
                {
                    "alias": "kosten-api",
                    "service": "kosten/kosten-api",
                    "port": 8443,
                    "podLabels": {"app.kubernetes.io/name": "kosten-api"},
                    "streams": ["versand"],
                    "workloadNamespace": "default",
                }
            ],
        )

        # Both normen-api (with audience) and kosten-api (without audience) concatenate cleanly and validate against schema.
        both = copy.deepcopy(core_base)
        both["spec"]["kosten"] = {
            "abbild": "sha256:" + "5" * 64,
            "zeitplan": "15 6 * * *",
            "api": {"enabled": True, "stream": "versand", "werkbankNamespace": "werkbank", "replicas": 1},
        }
        rc, rendered_both, err = render_with_tofu(self.tofu, self._render_manifest_inputs(both))
        self.assertEqual(rc, 0, err)
        jv_rc, jv_out = jv_validate(self.jv, SCHEMA_FILE, rendered_both)
        self.assertEqual(jv_rc, 0, jv_out)
        self.assertEqual(
            yaml.safe_load(rendered_both)["installation"]["core"]["hostServices"],
            [
                {
                    "alias": "normen-api",
                    "service": "rule-store/normen-api",
                    "port": 8443,
                    "podLabels": {
                        "app.kubernetes.io/name": "normen-api",
                        "app.kubernetes.io/instance": "normen",
                    },
                    "streams": ["versand"],
                    "workloadNamespace": "werkbank",
                    "audience": "nexus-normen-api",
                },
                {
                    "alias": "kosten-api",
                    "service": "kosten/kosten-api",
                    "port": 8443,
                    "podLabels": {"app.kubernetes.io/name": "kosten-api"},
                    "streams": ["versand"],
                    "workloadNamespace": "werkbank",
                },
            ],
        )

        # Negative OpenTofu variable validation on invalid kosten_api inputs.
        for bad_label, bad_api in (
            ("undeclared-stream", {"enabled": True, "stream": "other", "werkbankNamespace": "default", "replicas": 1}),
            ("kube-system-ns", {"enabled": True, "stream": "versand", "werkbankNamespace": "kube-system", "replicas": 1}),
            ("bad-replicas", {"enabled": True, "stream": "versand", "werkbankNamespace": "default", "replicas": 5}),
        ):
            bad_inputs = self._render_manifest_inputs(kosten_only)
            bad_inputs["kosten_api"] = bad_api
            rc_bad, _, err_bad = render_with_tofu(self.tofu, bad_inputs)
            self.assertNotEqual(rc_bad, 0, f"expected tofu validation refusal for {bad_label}")
            self.assertIn("kosten_api", err_bad)

    def test_negative_removed_volume_snapshot_class_fails_naming_key(self):
        main_tf = (ROOT_DIR / "main.tf").read_text(encoding="utf-8")
        mutated = re.sub(r'(?m)^\s*volumeSnapshotClass\s*=\s*"ebs-delete"\s*\n', "", main_tf)
        self.assertNotEqual(main_tf, mutated)
        inputs = terragrunt_inputs(self.terragrunt, "nordwind")
        rc, broken_yaml, err = render_with_tofu(self.tofu, inputs, main_tf_override=mutated)
        self.assertEqual(rc, 0, err)
        jv_rc, jv_out = jv_validate(self.jv, SCHEMA_FILE, broken_yaml)
        self.assertNotEqual(jv_rc, 0, "expected jv validation failure when volumeSnapshotClass is removed")
        self.assertIn("volumeSnapshotClass", jv_out)

    def test_plan_and_show_json_through_terragrunt(self):
        """Exercise the exact installation-diff plan + show -json Terragrunt flow offline against a local backend."""
        with tempfile.TemporaryDirectory(prefix="nw-inst-show-") as tmp:
            base = pathlib.Path(tmp).resolve()
            fake_repo = base / "repo"
            fake_home = base / "home"
            fake_home.mkdir()
            subprocess.run(["git", "init", "-q", str(fake_repo)], check=True)

            raw_root = (REPO_DIR / "infra" / "root.hcl").read_text(encoding="utf-8")
            local_root = re.sub(r'(?ms)^remote_state\s*\{.*?\n\}\n?', "", raw_root)
            self.assertNotEqual(local_root, raw_root)
            (fake_repo / "infra").mkdir(parents=True)
            (fake_repo / "infra" / "root.hcl").write_text(local_root, encoding="utf-8")

            shutil.copytree(REPO_DIR / "infra" / "installationen", fake_repo / "infra" / "installationen")
            shutil.copytree(REPO_DIR / "infra" / "konten", fake_repo / "infra" / "konten")
            (fake_repo / "infra" / "spiegel").mkdir(parents=True)
            shutil.copy2(IMAGES_TXT, fake_repo / "infra" / "spiegel" / "images.txt")

            inst_dir = fake_repo / "infra" / "installation"
            inst_dir.mkdir(parents=True)
            # Keep terragrunt.hcl verbatim so skip_outputs and mock_outputs_allowed_terraform_commands are tested as committed.
            shutil.copy2(ROOT_DIR / "terragrunt.hcl", inst_dir / "terragrunt.hcl")
            shutil.copy2(ROOT_DIR / "variables.tf", inst_dir / "variables.tf")
            shutil.copy2(ROOT_DIR / "outputs.tf", inst_dir / "outputs.tf")
            shutil.copytree(ROOT_DIR / "schema", inst_dir / "schema")
            raw_main = (ROOT_DIR / "main.tf").read_text(encoding="utf-8")
            local_main = re.sub(r'(?ms)^\s*backend\s+"s3"\s*\{.*?\n\s*\}\n?', "", raw_main)
            self.assertNotEqual(local_main, raw_main)
            (inst_dir / "main.tf").write_text(local_main, encoding="utf-8")

            stubs = {
                "infra/cell": (
                    'output "registry" { value = "999988887777.dkr.ecr.eu-central-1.amazonaws.com/stub" }\n'
                    'output "steuerung_selector" { value = { "ws.nordwind.example.org/pool" = "steuerung" } }\n'
                ),
                "infra/zentrale/wurzel": (
                    'output "api_url" { value = "https://forgejo.zentrale.svc.cluster.local:8444/api/v1" }\n'
                    'output "declaration_repo_url" { value = "https://forgejo.zentrale.svc.cluster.local:8444/stub-org/declarations.git" }\n'
                ),
                "infra/zentrale/keycloak": (
                    'output "issuer" { value = "https://keycloak.zentrale.svc.cluster.local:8443/realms/stub-realm" }\n'
                    'output "admin_url" { value = "https://keycloak.zentrale.svc.cluster.local:8443/admin/realms/stub-realm" }\n'
                    'output "issuer_ca_pem" { value = "-----BEGIN CERTIFICATE-----\\nU1RVQg==\\n-----END CERTIFICATE-----\\n" }\n'
                ),
                "infra/spire/aws": (
                    'output "trust_domain" { value = "stub.example.org" }\n'
                    'output "bundle_configmap" { value = "spire/spire-bundle" }\n'
                ),
                "infra/cell-addons": (
                    'output "metrics_query_url" { value = "https://mimir.observability.svc.cluster.local:9009/prometheus" }\n'
                ),
            }
            env = {
                k: v
                for k, v in os.environ.items()
                if not k.startswith(("AWS_", "TF_", "TG_", "TERRAGRUNT_")) and k != "KEYCLOAK_PROXY"
            }
            env["AWS_EC2_METADATA_DISABLED"] = "true"
            env["KUBECONFIG"] = "/dev/null"
            env["HOME"] = str(fake_home)
            env["INSTALLATION"] = "nordwind"
            env["INSTALLATION_DIFF"] = "1"
            env["TG_NO_COLOR"] = "true"
            env["TF_IN_AUTOMATION"] = "1"

            for rel, tf in stubs.items():
                stub_dir = fake_repo / rel
                stub_dir.mkdir(parents=True)
                (stub_dir / "terragrunt.hcl").write_text("# stub upstream unit\n", encoding="utf-8")
                (stub_dir / "main.tf").write_text(tf, encoding="utf-8")
                subprocess.run([self.tofu, "init", "-input=false", "-no-color"], cwd=stub_dir, env=env, check=True, capture_output=True)
                subprocess.run([self.tofu, "apply", "-auto-approve", "-input=false", "-no-color"], cwd=stub_dir, env=env, check=True, capture_output=True)

            tg_base = [self.terragrunt, "run", "--working-dir", str(inst_dir), "--non-interactive", "--no-tips"]
            for cmd in (["init", "-no-color"], ["workspace", "select", "-or-create", "nordwind"]):
                proc = subprocess.run(tg_base + ["--"] + cmd, env=env, capture_output=True, text=True, check=False)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

            plan_file = base / "plan"
            tg_diff = [
                self.terragrunt, "run", "--working-dir", str(inst_dir),
                "--non-interactive", "--tf-forward-stdout", "--log-level", "error", "--no-tips",
            ]
            plan_proc = subprocess.run(
                tg_diff + ["--", "plan", "-lock=false", f"-out={plan_file}", "-no-color"],
                env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(plan_proc.returncode, 0, plan_proc.stdout + plan_proc.stderr)

            # Drop upstream states so `show -json` proves both skip_outputs=true and mock_outputs_allowed_terraform_commands.
            for rel in stubs:
                (fake_repo / rel / "terraform.tfstate").unlink()

            show_proc = subprocess.run(
                tg_diff + ["--", "show", "-json", str(plan_file)],
                env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(show_proc.returncode, 0, show_proc.stdout + show_proc.stderr)
            rendered = json.loads(show_proc.stdout)["planned_values"]["outputs"]["installation_yaml"]["value"]

        jv_rc, jv_out = jv_validate(self.jv, SCHEMA_FILE, rendered)
        self.assertEqual(jv_rc, 0, jv_out)
        inst = yaml.safe_load(rendered)["installation"]
        self.assertEqual(inst["registry"]["url"], "oci://999988887777.dkr.ecr.eu-central-1.amazonaws.com/stub/spiegel")
        self.assertEqual(inst["identity"]["issuer"], "https://keycloak.zentrale.svc.cluster.local:8443/realms/stub-realm")
        self.assertEqual(inst["git"]["declarationRepo"], "https://forgejo.zentrale.svc.cluster.local:8444/stub-org/declarations.git")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--update-golden", action="store_true", help="Regenerate golden/nordwind.installation.yaml.")
    args = parser.parse_args(argv)
    if args.update_golden:
        tofu_bin = require_tool("tofu")
        tg_bin = require_tool("terragrunt")
        jv_bin = require_tool("jv")
        rc, rendered, err = render_with_tofu(tofu_bin, terragrunt_inputs(tg_bin, "nordwind"))
        if rc != 0:
            print(err, file=sys.stderr)
            return 1
        jv_rc, jv_out = jv_validate(jv_bin, SCHEMA_FILE, rendered)
        if jv_rc != 0:
            print(jv_out, file=sys.stderr)
            return 1
        GOLDEN_FILE.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN_FILE.write_text(rendered, encoding="utf-8")
        print(f"updated {GOLDEN_FILE.relative_to(REPO_DIR)}")
        return 0
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(InstallationRootTests)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
