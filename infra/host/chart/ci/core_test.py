#!/usr/bin/env python3
"""Offline verification of dual standalone vs spec.core host chart renders and core-enabled Zentrale DB role hooks (SPEC 4.11, 6.10, 6.11, Issues #13, #45).

Verifies that:
- standalone nordwind-golden.yaml (without spec.core) carries ZERO core resources, namespaces, or flags;
- core-golden.yaml (with spec.core and signer.kms: true) renders the complete core gateway (agentgateway v1.7.0
  strict SPIFFE 2A stream-mtls + disjoint internal W9 kernel-mtls + spec.ai.provider model backends with passthrough
  auth & TLS SNI + envoyproxy/ratelimit + valkey), the kernel prerequisites and Application/kernel (nexus_v2@1dc0962
  N60 EKS Pod Identity with serviceAccount=nexus-kernel-node, secrets.objectStore="", secrets.forgeToken="forge-token",
  signer.region + signer.serviceKey + signer.key with signer.endpoint="", egress.keyService public TCP 443
  excluding IMDS/VPC/Service CIDRs (matching egress.objectStore), zero AWS_* static keys, CiliumNetworkPolicy toEntities: [host] TCP 80, separate
  kern-migration-db & kern-node-db & forge-token ExternalSecrets, declared Ed25519 public key from rueck flowing into
  both declarations.keys and ConfigMap/nexus-cell-key-list with matching canonical SHA-256 digest and kinds containing
  both gate and checkpoint, zero example-* key IDs), renewable ConfigMap/metrics-ca in controller.namespace, and
  coreEnabled=true on Application/observability;
- KMS mode defaults (kinds=[gate, checkpoint], from=1970-01-01T00:00:00Z), KMS mode merged with extra rotated keys in
  spec.core.keyList, harbor.yaml Pass-1/Pass-2 renders, pass-1 (kernelReady: false without RDS/KMS signer) holding back
  both Application/kernel and ConfigMap/nexus-cell-key-list, and backwards-compatible endpoint/.invalid signer variants
  all render cleanly;
- optional spec.core.publish passes declarations.publish and publish rights in declarations.calls;
- schema and template guards refuse mixing kms & endpoint, missing gate/checkpoint kinds, duplicate key IDs, example-*
  key IDs, malformed KMS public keys, and removed spec.core.rotation;
- infra/zentrale with coreEnabled=true bootstraps kern_owner/kern_node in zentrale's existing datenbank-rollen Job
  with hook-failed cleanup (zero RDS master access in namespace core) and passes access_check.py alongside
  core-golden.yaml;
- no private keys, passwords, signing keys, or static AWS credentials appear in any rendered Secret.
"""

import copy
import hashlib
import importlib.util
import json
import pathlib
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


class CoreHostChartTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.standalone = load_docs(STANDALONE_GOLDEN)
        cls.core = load_docs(CORE_GOLDEN)
        cls.core_by_id = by_id(cls.core)

    def test_standalone_golden_has_zero_core_objects(self):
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
                    ("ExternalSecret", "forge-token"),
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

    def test_core_gateway_strict_spiffe_2a_ai_backends_and_ratelimit_valkey(self):
        self.assertIn(("Namespace", None, "core-gateway"), self.core_by_id)
        gw_ns = self.core_by_id[("Namespace", None, "core-gateway")]
        self.assertEqual(gw_ns["metadata"]["labels"]["pod-security.kubernetes.io/enforce"], "restricted")

        # Strict SPIFFE-only stream-mtls (2A) + disjoint internal kernel-mtls (W9).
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

        # ClusterSPIFFEIDs include replicated vCluster workspace/* DNS SANs so Stream pods pass TLS verification.
        gw_spiffe = self.core_by_id[("ClusterSPIFFEID", None, "core-gateway")]
        self.assertIn("gateway.workspace.svc", gw_spiffe["spec"]["dnsNameTemplates"])
        self.assertIn("gateway.workspace.svc.cluster.local", gw_spiffe["spec"]["dnsNameTemplates"])
        kern_spiffe = self.core_by_id[("ClusterSPIFFEID", None, "nexus-kernel")]
        self.assertIn("kernel.workspace.svc", kern_spiffe["spec"]["dnsNameTemplates"])
        self.assertIn("kernel.workspace.svc.cluster.local", kern_spiffe["spec"]["dnsNameTemplates"])

        # Model backends use spec.ai.provider (required for unit: Tokens accounting) + passthrough auth + TLS SNI.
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
            self.assertEqual(be["spec"]["policies"]["auth"], {"passthrough": {}})
            self.assertEqual(be["spec"]["policies"]["tls"], {"sni": default_host})

        # Identity token backend points to standing Keycloak with renewable identity-ca ConfigMap.
        id_be = self.core_by_id[("AgentgatewayBackend", "core-gateway", "identity-token-endpoint")]
        self.assertEqual(id_be["spec"]["static"], {"host": "keycloak.zentrale.svc.cluster.local", "port": 8443})
        self.assertEqual(id_be["spec"]["policies"]["tls"]["caCertificateRefs"][0]["name"], "identity-ca")

        # envoyproxy/ratelimit + valkey under PodSecurity restricted.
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

        # agentgateway controller enables AgentgatewayModel CRD and admits xDS 9978 from core-gateway.
        agw_app = self.core_by_id[("Application", "argocd", "agentgateway")]
        self.assertIs(agw_app["spec"]["source"]["helm"]["valuesObject"]["agentgatewayModels"]["enabled"], True)
        ctrl_np = self.core_by_id[("NetworkPolicy", "agentgateway-system", "entry-controller")]
        peers = ctrl_np["spec"]["ingress"][0]["from"]
        self.assertTrue(any(p.get("namespaceSelector", {}).get("matchLabels", {}).get("kubernetes.io/metadata.name") == "core-gateway" for p in peers))

    def test_kernel_pod_identity_cilium_rule_key_list_and_zero_static_s3_keys(self):
        # Live EKS Cilium v1.20.5 chained-mode rule for Pod Identity (169.254.170.23:80 -> host entity).
        cnp = self.core_by_id[("CiliumNetworkPolicy", "core", "nexus-kernel-pod-identity")]
        self.assertEqual(
            cnp["spec"]["endpointSelector"]["matchLabels"],
            {"app.kubernetes.io/name": "nexus-kernel", "app.kubernetes.io/component": "node"},
        )
        self.assertEqual(
            cnp["spec"]["egress"],
            [{"toEntities": ["host"], "toPorts": [{"ports": [{"port": "80", "protocol": "TCP"}]}]}],
        )

        # Kernel ServiceAccount bound by EKS Pod Identity; mounts no Kubernetes API token.
        sa = self.core_by_id[("ServiceAccount", "core", "nexus-kernel-node")]
        self.assertIs(sa["automountServiceAccountToken"], False)

        # Kernel Application uses nexus_v2@1dc0962 N60 Pod Identity + AWS KMS Ed25519 contract with ZERO static keys.
        app = self.core_by_id[("Application", "argocd", "kernel")]
        vals = app["spec"]["source"]["helm"]["valuesObject"]
        self.assertEqual(vals["serviceAccount"], "nexus-kernel-node")
        self.assertEqual(vals["secrets"]["objectStore"], "")
        self.assertEqual(vals["secrets"]["forgeToken"], "forge-token")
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
        # AWS KMS Ed25519 direct signing: endpoint empty, region + serviceKey + key populated, TCP 443 egress rule.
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
        self.assertNotIn("publish", vals["declarations"])
        self.assertNotIn("calls", vals["declarations"])

        # Canonical declarations.keys.list populated from rueck.kernSignerPublicKey (zero manual keyList copy).
        kl = vals["declarations"]["keys"]
        self.assertIsInstance(kl["list"], dict)
        self.assertIn("keys", kl["list"])
        self.assertFalse(str(vals["signer"]["key"]).startswith("example-"))
        for key_entry in kl["list"]["keys"]:
            self.assertFalse(str(key_entry["id"]).startswith("example-"))
        k0 = kl["list"]["keys"][0]
        self.assertEqual(k0["id"], "node-1")
        self.assertEqual(k0["scheme"], "ed25519")
        self.assertEqual(k0["public"], "22d10810db610559ff9bb65c36c44244832d024d996ed2fc1a11e34a68618add")
        self.assertIn("gate", k0["kinds"])
        self.assertIn("checkpoint", k0["kinds"])
        self.assertEqual(k0["kinds"], ["gate", "checkpoint", "report"])

        kl_cm = self.core_by_id[("ConfigMap", "ws-ctrl", "nexus-cell-key-list")]
        raw_json = kl_cm["data"]["key-list.json"]
        self.assertEqual(json.loads(raw_json), kl["list"])
        self.assertEqual("sha256:" + hashlib.sha256(raw_json.encode("utf-8")).hexdigest(), kl["digest"])
        self.assertEqual(kl["digest"], "sha256:145e329db0d47e16b6903afbb9cc4b872f26f4f80a79e35885f9bdc56a1ad1a4")

        # Separate DB credentials with no sslmode= query param + read-only forge-token; NO Argo CD PostSync hook in host chart.
        for es_name, role in (("kern-migration-db", "kern_owner"), ("kern-node-db", "kern_node")):
            es = self.core_by_id[("ExternalSecret", "core", es_name)]
            url_tpl = es["spec"]["target"]["template"]["data"]["url"]
            self.assertIn(f"postgresql://{role}:", url_tpl)
            self.assertNotIn("sslmode", url_tpl)
        forge_es = self.core_by_id[("ExternalSecret", "core", "forge-token")]
        self.assertEqual(forge_es["spec"]["data"][0]["remoteRef"]["key"], "fabrik/werk/nordwind/core/forge-token")
        self.assertFalse(
            any((d.get("metadata") or {}).get("annotations", {}).get("argocd.argoproj.io/hook") for d in self.core),
            "host chart must not rely on Argo CD hooks (kern roles run inside zentrale release datenbank-rollen)",
        )

        # Renewable Mimir CA ConfigMap in controller namespace + coreEnabled on observability Application.
        metrics_ca = self.core_by_id[("ConfigMap", "ws-ctrl", "metrics-ca")]
        self.assertIn("BEGIN CERTIFICATE", metrics_ca["data"]["ca.crt"])
        obs_app = self.core_by_id[("Application", "argocd", "observability")]
        self.assertIs(obs_app["spec"]["source"]["helm"]["valuesObject"]["coreEnabled"], True)

    def test_pass1_kms_defaults_rotation_and_endpoint_variants(self):
        base_core = yaml.safe_load(CORE_VALUES.read_text(encoding="utf-8"))

        # Pass 1 in KMS mode: kernelReady false (no rdsHost, no kernBlobs, no kernSigner*) and missing zentraleCa.
        # Both Application/kernel AND ConfigMap/nexus-cell-key-list wait cleanly on <<rueck:kernSignerPublicKey>>.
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
        self.assertNotIn(("ConfigMap", "ws-ctrl", "nexus-cell-key-list"), p1_by_id)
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
        r_vals = r_by_id[("Application", "argocd", "kernel")]["spec"]["source"]["helm"]["valuesObject"]
        r_keys = r_vals["declarations"]["keys"]["list"]["keys"]
        self.assertEqual([k["id"] for k in r_keys], ["node-kms-2", "node-1"])
        self.assertEqual(r_keys[0]["kinds"], ["gate", "checkpoint"])
        self.assertEqual(r_keys[0]["from"], "1970-01-01T00:00:00Z")
        self.assertEqual(r_keys[0]["public"], base_core["rueck"]["kernSignerPublicKey"])
        r_cm_json = r_by_id[("ConfigMap", "ws-ctrl", "nexus-cell-key-list")]["data"]["key-list.json"]
        self.assertEqual(json.loads(r_cm_json), r_vals["declarations"]["keys"]["list"])
        self.assertEqual("sha256:" + hashlib.sha256(r_cm_json.encode("utf-8")).hexdigest(), r_vals["declarations"]["keys"]["digest"])

        # Backwards-compatible endpoint mode (.invalid fail-closed AND external signer) + models + publish.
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
        inv_vals = inv_by_id[("Application", "argocd", "kernel")]["spec"]["source"]["helm"]["valuesObject"]
        self.assertEqual(inv_vals["signer"], {"endpoint": "signer-unconfigured.core.invalid:8080", "key": "node-1"})
        self.assertEqual(
            inv_vals["egress"]["keyService"],
            [{"to": [{"podSelector": {"matchLabels": {"fabrik.example.org/signer": "unconfigured"}}}],
              "ports": [{"protocol": "TCP", "port": 8080}]}],
        )

        variant = copy.deepcopy(invalid_ep)
        variant["spec"]["core"]["models"] = {
            "hosted": {"host": "api.models.example.org", "port": 443, "tls": True},
            "selfHosted": {"host": "vllm.inference.svc.cluster.local", "port": 8000, "tls": False},
        }
        variant["spec"]["core"]["signer"]["endpoint"] = "signer.external.example.org:8443"
        variant["spec"]["core"]["publish"] = {
            "chain": "publish/blobs",
            "task": "betrieb/publish",
            "max": 65536,
            "subjects": ["spiffe://nordwind.example.org/core/b6-publish-probe"],
        }
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as f:
            yaml.safe_dump(variant, f)
            f.flush()
            v_by_id = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, f.name))
        self.assertEqual(v_by_id[("AgentgatewayBackend", "core-gateway", "hosted-models")]["spec"]["policies"]["tls"], {"sni": "api.models.example.org"})
        self.assertNotIn("tls", v_by_id[("AgentgatewayBackend", "core-gateway", "self-hosted-models")]["spec"]["policies"])
        gw_egress = v_by_id[("NetworkPolicy", "core-gateway", "model-gateway")]["spec"]["egress"]
        self.assertIn(
            {"to": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "inference"}}}], "ports": [{"protocol": "TCP", "port": 8000}]},
            gw_egress,
        )
        self.assertTrue(any(r["ports"] == [{"protocol": "TCP", "port": 443}] and "ipBlock" in r["to"][0] for r in gw_egress))
        k_vals = v_by_id[("Application", "argocd", "kernel")]["spec"]["source"]["helm"]["valuesObject"]
        k_egress = k_vals["egress"]["keyService"]
        self.assertEqual(len(k_egress), 1)
        self.assertEqual(k_egress[0]["ports"], [{"protocol": "TCP", "port": 8443}])
        self.assertIn("ipBlock", k_egress[0]["to"][0])
        self.assertEqual(k_vals["declarations"]["publish"], {"chain": "publish/blobs", "task": "betrieb/publish", "max": 65536})
        self.assertEqual(
            k_vals["declarations"]["calls"],
            [{"subject": "spiffe://nordwind.example.org/core/b6-publish-probe", "call": "publish", "capability": "", "object_type": ""}],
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

    def test_invalid_signer_key_ids_kinds_and_removed_rotation_refused(self):
        # Matching nexus_v2@1dc0962 (N59a, N60): host chart schema & template refuse example-* key IDs,
        # mixing kms and endpoint, missing checkpoint/gate kinds, duplicate key IDs, bad public hex, and rotation.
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

        # Boundary: 1 KMS key + 63 extra keys (= 64) renders cleanly; 1 + 64 (= 65 > 64) is refused below.
        at_limit = copy.deepcopy(base_core)
        at_limit["spec"]["core"]["keyList"] = extra_keylist(63)
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as f:
            yaml.safe_dump(at_limit, f)
            f.flush()
            lim_by_id = by_id(render_helm(HOST_CHART, "argocd", MANIFEST, HOST_VALUES, f.name))
        lim_keys = lim_by_id[("Application", "argocd", "kernel")]["spec"]["source"]["helm"]["valuesObject"]["declarations"]["keys"]["list"]["keys"]
        self.assertEqual(len(lim_keys), 64)

        for label, expected_parts, mutate in (
            ("signer-example", ("/spec/core/signer/key", "'not' failed"), lambda c: c["spec"]["core"]["signer"].update(key="example-gate")),
            ("signer-special-char", ("/spec/core/signer/key",), lambda c: c["spec"]["core"]["signer"].update(key="node&1")),
            ("mix-kms-endpoint", ("/spec/core/signer", "oneOf"), lambda c: c["spec"]["core"]["signer"].update(endpoint="signer.core.invalid:8080")),
            ("endpoint-without-keylist", ("spec.core.keyList is required when spec.core.signer.endpoint is set",), lambda c: c["spec"]["core"].update(signer={"endpoint": "signer-unconfigured.core.invalid:8080", "key": "node-1"})),
            ("missing-checkpoint", ("must include both gate and checkpoint",), lambda c: c["spec"]["core"]["signer"].update(kinds=["gate", "report"])),
            ("missing-gate", ("must include both gate and checkpoint",), lambda c: c["spec"]["core"]["signer"].update(kinds=["checkpoint", "report"])),
            ("bad-pubkey", ("rueck.kernSignerPublicKey must be a non-zero 64-char",), lambda c: c["rueck"].update(kernSignerPublicKey="0" * 64)),
            ("rotation", ("/spec/core", "additional properties 'rotation' not allowed"), lambda c: c["spec"]["core"].update(rotation=0)),
            ("merged-keylist-exceeds-64", ("merged kernel key list has 65 keys (max 64)",), lambda c: c["spec"]["core"].update(keyList=extra_keylist(64))),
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

    def test_no_secret_holds_private_or_credential_material(self):
        # Only kern-db-ca may be a Secret in core-golden (public AWS RDS CA certs only, required by kernel/deploy).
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
        # Namespace core never holds an ExternalSecret referencing rds!db-*.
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


if __name__ == "__main__":
    unittest.main()
