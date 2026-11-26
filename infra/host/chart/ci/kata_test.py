"""Offline render check for Kata RuntimeClass, installer DaemonSet, VAP, and EC2NodeClass default vs sandboxed (B5)."""

import pathlib
import subprocess
import tempfile
import unittest

import yaml

CI_DIR = pathlib.Path(__file__).resolve().parent
CHART = CI_DIR.parent
ROOT = CHART.parents[2]
MANIFEST = ROOT / "infra" / "installationen" / "nordwind.yaml"
VALUES = CI_DIR / "nordwind-values.yaml"
GOLDEN = CI_DIR / "nordwind-golden.yaml"


def load_docs(text):
    return [d for d in yaml.safe_load_all(text) if isinstance(d, dict) and d.get("kind")]


def find_one(docs, kind, name):
    found = [d for d in docs if d["kind"] == kind and d["metadata"]["name"] == name]
    assert len(found) == 1, f"expected one {kind}/{name}, found {len(found)}"
    return found[0]


def render_host(manifest_path, extra_args=()):
    out = subprocess.run(
        ["helm", "template", "host", "--namespace", "argocd", str(CHART), "-f", str(manifest_path), "-f", str(VALUES), *extra_args],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return load_docs(out)


class KataAndSandboxedRender(unittest.TestCase):
    def test_golden_kata_and_karpenter_invariants(self):
        docs = load_docs(GOLDEN.read_text(encoding="utf-8"))

        rc = find_one(docs, "RuntimeClass", "kata-clh-runtime-rs")
        self.assertEqual(rc["scheduling"]["nodeSelector"], {"ws.nordwind.example.org/runtime": "sandboxed"})
        self.assertNotIn("tolerations", rc["scheduling"])

        vap = find_one(docs, "ValidatingAdmissionPolicy", "kata-installer-node-scope")
        first_expr = vap["spec"]["validations"][0]["expression"]
        self.assertIn("ws.nordwind.example.org/runtime", first_expr)
        self.assertIn("'sandboxed'", first_expr)
        self.assertNotIn("/kata", first_expr)

        ds = find_one(docs, "DaemonSet", "kata-deploy")
        self.assertEqual(ds["spec"]["updateStrategy"], {"type": "OnDelete"})
        pod_spec = ds["spec"]["template"]["spec"]
        self.assertEqual(pod_spec["nodeSelector"], {"ws.nordwind.example.org/runtime": "sandboxed"})
        self.assertEqual(
            pod_spec["tolerations"],
            [{"effect": "NoSchedule", "key": "ws.nordwind.example.org/pool", "operator": "Exists"}],
        )

        sandboxed = find_one(docs, "EC2NodeClass", "sandboxed")
        self.assertEqual(sandboxed["spec"].get("cpuOptions"), {"nestedVirtualization": "enabled"})
        self.assertEqual(sandboxed["spec"].get("kubelet"), {"maxPods": 110})
        self.assertIn("podPidsLimit: 4096", sandboxed["spec"]["userData"])
        self.assertNotIn("--node-labels", sandboxed["spec"]["userData"])
        self.assertNotIn("kata", sandboxed["spec"]["userData"])
        self.assertEqual(sandboxed["spec"]["metadataOptions"]["httpPutResponseHopLimit"], 1)
        self.assertEqual(sandboxed["spec"]["metadataOptions"]["httpTokens"], "required")

        default_nc = find_one(docs, "EC2NodeClass", "default")
        self.assertNotIn("cpuOptions", default_nc["spec"])
        self.assertEqual(default_nc["spec"].get("kubelet"), {"maxPods": 110})
        self.assertNotIn("--node-labels", default_nc["spec"]["userData"])
        self.assertNotIn("kata", default_nc["spec"]["userData"])

        shared = find_one(docs, "NodePool", "shared")
        self.assertEqual(shared["spec"]["limits"]["cpu"], "8")
        self.assertEqual(shared["spec"]["template"]["spec"]["nodeClassRef"]["name"], "default")
        self.assertEqual(shared["spec"]["template"]["metadata"]["labels"], {"ws.nordwind.example.org/pool": "shared"})
        # Asleep Argo CD prunes it, and a drain blocked by a PodDisruptionBudget ends (docs/SPEC.md 7.1).
        self.assertEqual(shared["metadata"]["annotations"]["argocd.argoproj.io/sync-options"], "Prune=true")
        self.assertEqual(shared["spec"]["template"]["spec"]["terminationGracePeriod"], "10m")
        self.assertEqual(
            shared["spec"]["template"]["spec"]["startupTaints"],
            [{"key": "node.cilium.io/agent-not-ready", "value": "true", "effect": "NoSchedule"}],
        )
        karpenter = find_one(docs, "Deployment", "karpenter")
        self.assertEqual(karpenter["spec"]["template"]["spec"]["priorityClassName"], "system-cluster-critical")

    def test_asleep_renders_no_shared_pool_and_keeps_the_node_classes(self):
        docs = render_host(MANIFEST, ("--set", "spec.betrieb=schlaf"))
        self.assertEqual([d for d in docs if d["kind"] == "NodePool"], [])
        find_one(docs, "EC2NodeClass", "default")
        find_one(docs, "EC2NodeClass", "sandboxed")
        self.assertEqual(len(docs), len(load_docs(GOLDEN.read_text(encoding="utf-8"))) - 1)

    def test_only_schlaf_drops_the_pool_and_a_typo_fails_the_render(self):
        # With Prune=true a render that dropped the pool while awake would drain every shared node.
        find_one(render_host(MANIFEST, ("--set", "spec.betrieb=wach")), "NodePool", "shared")
        for typo in ("Schlaf", "sleep", "aus"):
            with self.subTest(betrieb=typo), self.assertRaises(subprocess.CalledProcessError):
                render_host(MANIFEST, ("--set", f"spec.betrieb={typo}"))

    def test_nested_virtualization_false_omits_cpu_options(self):
        docs = render_host(MANIFEST, ("--set", "spec.knoten.sandboxed.nestedVirtualization=false"))
        sandboxed = find_one(docs, "EC2NodeClass", "sandboxed")
        self.assertNotIn("cpuOptions", sandboxed["spec"])
        self.assertNotIn("--node-labels", sandboxed["spec"]["userData"])

    def test_omitted_sandboxed_defaults_to_nested_virtualization_enabled(self):
        doc = yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))
        doc["spec"]["knoten"].pop("sandboxed", None)
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "manifest.yaml"
            path.write_text(yaml.safe_dump(doc), encoding="utf-8")
            docs = render_host(path)
        sandboxed = find_one(docs, "EC2NodeClass", "sandboxed")
        self.assertEqual(sandboxed["spec"].get("cpuOptions"), {"nestedVirtualization": "enabled"})


if __name__ == "__main__":
    unittest.main()
