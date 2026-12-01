"""Input lint of unified account capacity limits (via infra/cell/kapazitaet) and sandboxed instance families (docs/SPEC.md 4.1, B5)."""

import pathlib
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
CHECK = HERE / "check.py"
ACCOUNT_SRC = HERE / "999988887777.yaml"
MANIFEST_SRC = ROOT / "infra" / "installationen" / "nordwind.yaml"


def run_check(account_text, manifest_text, extra_manifests=None, relative_from_konten=False):
    """Run infra/konten/check.py on an isolated infra/{konten,installationen} fixture and return CompletedProcess."""
    with tempfile.TemporaryDirectory() as tmp:
        base = pathlib.Path(tmp) / "infra"
        (base / "konten").mkdir(parents=True)
        (base / "installationen").mkdir(parents=True)
        account_file = base / "konten" / "999988887777.yaml"
        account_file.write_text(account_text, encoding="utf-8")
        (base / "installationen" / "nordwind.yaml").write_text(manifest_text, encoding="utf-8")
        for name, text in (extra_manifests or {}).items():
            (base / "installationen" / name).write_text(text, encoding="utf-8")
        arg = "999988887777.yaml" if relative_from_konten else str(account_file)
        cwd = str(base / "konten") if relative_from_konten else None
        return subprocess.run(
            [sys.executable, str(CHECK), arg],
            cwd=cwd,
            capture_output=True,
            text=True,
            check=False,
        )


class CapacityLimits(unittest.TestCase):
    def setUp(self):
        self.account = ACCOUNT_SRC.read_text(encoding="utf-8")
        self.manifest = MANIFEST_SRC.read_text(encoding="utf-8")

    def test_example_passes_and_relative_path_from_konten_works(self):
        # nordwind: 8 managed vCPU (system 2 x 2 + steuerung 2 + nat 2) + 8 shared = 16 <= vcpuGesamt 16.
        res = run_check(self.account, self.manifest)
        self.assertEqual(res.returncode, 0, res.stderr)
        rel = run_check(self.account, self.manifest, relative_from_konten=True)
        self.assertEqual(rel.returncode, 0, rel.stderr)

    def test_malformed_owner_manifest_reports_finding_without_traceback(self):
        res = run_check(self.account, "not: [valid\n")
        self.assertEqual(res.returncode, 1)
        self.assertNotIn("Traceback", res.stderr)
        self.assertIn("cannot read", res.stderr)

    def test_managed_plus_shared_cpu_exceeding_vcpu_gesamt_exits_1(self):
        # 8 managed + 9 shared = 17 > vcpuGesamt 16 (refused by infra/cell/kapazitaet).
        over = self.manifest.replace('cpu: "8"', 'cpu: "9"', 1)
        self.assertNotEqual(over, self.manifest)
        res = run_check(self.account, over)
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn("exceeds spec.kapazitaet.vcpuGesamt", res.stderr)
        self.assertIn("shared=9", res.stderr)

        # Raising managed compute (systemKnoten: 3 -> 10 managed + 8 shared = 18 > 16) also fails the one sum.
        more_managed = self.manifest.replace("systemKnoten: 2", "systemKnoten: 3", 1)
        res = run_check(self.account, more_managed)
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn("exceeds spec.kapazitaet.vcpuGesamt", res.stderr)

    def test_millicore_decimal_and_unquoted_float_cpu_limits(self):
        at_bound = self.manifest.replace('cpu: "8"', 'cpu: "8000m"', 1)
        self.assertEqual(run_check(self.account, at_bound).returncode, 0)

        over_milli = self.manifest.replace('cpu: "8"', 'cpu: "8001m"', 1)
        res = run_check(self.account, over_milli)
        self.assertEqual(res.returncode, 1)
        self.assertIn("exceeds spec.kapazitaet.vcpuGesamt", res.stderr)

        over_dec = self.manifest.replace('cpu: "8"', 'cpu: "8.5"', 1)
        res = run_check(self.account, over_dec)
        self.assertEqual(res.returncode, 1)
        self.assertIn("exceeds spec.kapazitaet.vcpuGesamt", res.stderr)

        valid_float = self.manifest.replace('cpu: "8"', 'cpu: 1.5', 1)
        self.assertEqual(run_check(self.account, valid_float).returncode, 0)

        over_float = self.manifest.replace('cpu: "8"', 'cpu: 8.5', 1)
        res = run_check(self.account, over_float)
        self.assertEqual(res.returncode, 1)
        self.assertIn("exceeds spec.kapazitaet.vcpuGesamt", res.stderr)

        bad_qty = self.manifest.replace('cpu: "8"', 'cpu: "0"', 1)
        res = run_check(self.account, bad_qty)
        self.assertEqual(res.returncode, 1)
        self.assertIn("not a positive CPU quantity", res.stderr)

    def test_sum_of_managed_and_multiple_karpenter_pools(self):
        # 8 managed + 6 shared + 2 sandboxed = 16 <= 16 passes; + 3 sandboxed = 17 > 16 fails.
        fits = self.manifest.replace(
            '      limits:\n        cpu: "8"\n        memory: 64Gi',
            '      limits:\n        cpu: "6"\n        memory: 32Gi',
            1,
        ).replace(
            "      nestedVirtualization: true",
            '      limits:\n        cpu: "2"\n        memory: 16Gi\n      nestedVirtualization: true',
            1,
        )
        self.assertEqual(run_check(self.account, fits).returncode, 0)

        over = fits.replace('cpu: "2"', 'cpu: "3"', 1)
        res = run_check(self.account, over)
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn("exceeds spec.kapazitaet.vcpuGesamt", res.stderr)
        self.assertIn("sandboxed=3", res.stderr)

    def test_vorhanden_account_enforces_unified_capacity(self):
        vorhanden = (
            'apiVersion: fabrik.example.org/v1alpha1\n'
            'kind: Konto\n'
            'metadata:\n'
            '  name: "999988887777"\n'
            'spec:\n'
            '  kontoObjekte: vorhanden\n'
            '  region: eu-central-1\n'
            '  stateBucket:\n'
            '    name: nordwind-999988887777-state\n'
            '  kapazitaet:\n'
            '    vcpuJeInstanz: 4\n'
            '    instanzen: 6\n'
            '    vcpuGesamt: 16\n'
            '    vcpu:\n'
            '      t4g.nano: 2\n'
            '      t4g.medium: 2\n'
            '      t4g.large: 2\n'
            '      m7i.xlarge: 4\n'
        )
        self.assertEqual(run_check(vorhanden, self.manifest).returncode, 0)
        over = self.manifest.replace('cpu: "8"', 'cpu: "9"', 1)
        res = run_check(vorhanden, over)
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn("exceeds spec.kapazitaet.vcpuGesamt", res.stderr)

    def test_sandboxed_instance_families_defaults_and_fail_closed(self):
        # ARM Graviton family m7g is refused for nested virtualization even though m7g.xlarge is in spec.kapazitaet.vcpu.
        graviton = self.manifest.replace("        - m7i", "        - m7g", 1)
        res = run_check(self.account, graviton)
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn("does not support AWS EC2 nested virtualization", res.stderr)

        # Older x86 family without AWS EC2 nested virtualization (m6i) is refused when nestedVirtualization is true.
        old_x86 = self.manifest.replace("        - m7i", "        - m6i", 1)
        old_x86_acc = self.account.replace("      m7i.xlarge: 4", "      m6i.xlarge: 4", 1)
        res = run_check(old_x86_acc, old_x86)
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn("does not support AWS EC2 nested virtualization", res.stderr)

        # ARM Graviton family m7g is also refused in bare-metal mode (kata-deploy runs amd64 shims only).
        graviton_metal = graviton.replace("nestedVirtualization: true", "nestedVirtualization: false", 1)
        graviton_metal_acc = (
            self.account
            .replace("    vcpuJeInstanz: 4", "    vcpuJeInstanz: 64", 1)
            .replace("    vcpuGesamt: 16", "    vcpuGesamt: 96", 1)
            .replace("      m7g.xlarge: 4", "      m7g.metal-16xl: 64", 1)
        )
        res = run_check(graviton_metal_acc, graviton_metal)
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn("does not support x86_64 bare-metal", res.stderr)

        # Hyphenated -flex families (m7i-flex) are refused in both nested-virt and bare-metal modes (aligned with layer schema).
        flex_nested = self.manifest.replace("        - m7i", "        - m7i-flex", 1)
        res = run_check(self.account, flex_nested)
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn("does not support AWS EC2 nested virtualization", res.stderr)

        flex_metal = self.manifest.replace("nestedVirtualization: true", "nestedVirtualization: false", 1).replace("        - m7i", "        - m7i-flex", 1)
        res = run_check(self.account, flex_metal)
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn("does not support x86_64 bare-metal", res.stderr)

        # Supported family missing from spec.kapazitaet.vcpu fails.
        unlisted = self.manifest.replace("        - m7i", "        - c7i", 1)
        res = run_check(self.account, unlisted)
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn("spec.knoten.sandboxed.instanceFamilies", res.stderr)
        self.assertIn("spec.kapazitaet.vcpu allows no", res.stderr)

        # Empty-size entry "m7i." must not satisfy family "m7i".
        empty_size = self.account.replace("      m7i.xlarge: 4", "      m7i.: 4", 1)
        res = run_check(empty_size, self.manifest)
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn("spec.knoten.sandboxed.instanceFamilies", res.stderr)

        # Family whose only type exceeds vcpuJeInstanz fails.
        too_big = self.account.replace("      m7i.xlarge: 4", "      m7i.2xlarge: 8", 1)
        res = run_check(too_big, self.manifest)
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn("vcpuJeInstanz", res.stderr)

        # Bare-metal mode with omitted instanceFamilies still applies default [m7i] and fails without .metal.
        bare_default_fam = self.manifest.replace(
            "      nestedVirtualization: true\n      instanceFamilies:\n        - m7i",
            "      nestedVirtualization: false",
            1,
        )
        res = run_check(self.account, bare_default_fam)
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn("bare-metal", res.stderr)

        # Bare-metal mode passes with .metal* within limits; nested-virt mode rejects .metal-only accounts.
        metal_manifest = self.manifest.replace("nestedVirtualization: true", "nestedVirtualization: false", 1)
        metal_account = (
            self.account
            .replace("    vcpuJeInstanz: 4", "    vcpuJeInstanz: 96", 1)
            .replace("    vcpuGesamt: 16", "    vcpuGesamt: 96", 1)
            .replace("      m7i.xlarge: 4", "      m7i.metal-24xl: 96", 1)
        )
        self.assertEqual(run_check(metal_account, metal_manifest).returncode, 0)
        res = run_check(metal_account, self.manifest)
        self.assertEqual(res.returncode, 1)
        self.assertIn("nested-virtualization (non-.metal)", res.stderr)

        # Malformed sandboxed fields fail closed instead of misclassifying or skipping.
        null_nv = self.manifest.replace("nestedVirtualization: true", "nestedVirtualization: null", 1)
        res = run_check(self.account, null_nv)
        self.assertEqual(res.returncode, 1)
        self.assertIn("nestedVirtualization", res.stderr)
        self.assertIn("must be a boolean", res.stderr)

        str_nv = self.manifest.replace("nestedVirtualization: true", 'nestedVirtualization: "false"', 1)
        res = run_check(self.account, str_nv)
        self.assertEqual(res.returncode, 1)
        self.assertIn("must be a boolean", res.stderr)

        null_sb = self.manifest.replace(
            "    sandboxed:\n      nestedVirtualization: true\n      instanceFamilies:\n        - m7i",
            "    sandboxed: null",
            1,
        )
        res = run_check(self.account, null_sb)
        self.assertEqual(res.returncode, 1)
        self.assertIn("must be a mapping", res.stderr)

    def test_normen_prover_amd64_pool_counted_in_unified_capacity(self):
        # Active governance.proverTools emits NodePool/normen-prover-amd64 (limits.cpu: "4") and must fit vcpuGesamt.
        prover_block = (
            "  components:\n"
            "    normen:\n"
            "      governance:\n"
            "        enabled: true\n"
            "        proverTools:\n"
            "          pvcName: normen-prover-tools-pvc\n"
        )
        # 8 managed + 8 shared + 4 normen-prover-amd64 = 20 > vcpuGesamt 16 -> refused.
        over = self.manifest + prover_block
        res = run_check(self.account, over)
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn("exceeds spec.kapazitaet.vcpuGesamt", res.stderr)
        self.assertIn("normen-prover-amd64=4", res.stderr)

        # Lowering shared CPU to 4 (8 managed + 4 shared + 4 normen-prover-amd64 = 16 <= 16) passes.
        fits = over.replace('cpu: "8"', 'cpu: "4"', 1)
        self.assertEqual(run_check(self.account, fits).returncode, 0)

        # Account with vcpuJeInstanz < 4 refuses active normen-prover-amd64 (allows xlarge = 4 vCPU).
        low_per_inst = self.account.replace("vcpuJeInstanz: 4", "vcpuJeInstanz: 2", 1).replace("      m7i.xlarge: 4\n", "", 1)
        fits_no_sb = fits.replace("    sandboxed:\n      nestedVirtualization: true\n      instanceFamilies:\n        - m7i\n", "", 1)
        res_per_inst = run_check(low_per_inst, fits_no_sb)
        self.assertEqual(res_per_inst.returncode, 1, res_per_inst.stdout + res_per_inst.stderr)
        self.assertIn("normen-prover-amd64", res_per_inst.stderr)
        self.assertIn("vcpuJeInstanz", res_per_inst.stderr)

        # Dormant proverTools with governance.enabled: false does not reserve the 4 vCPU pool.
        dormant = over.replace("enabled: true", "enabled: false", 1)
        self.assertEqual(run_check(self.account, dormant).returncode, 0)

    def test_other_account_installation_does_not_affect_this_account(self):
        other = self.manifest.replace('999988887777', '1' * 12, 1).replace('cpu: "8"', 'cpu: "64"', 1)
        res = run_check(self.account, self.manifest, extra_manifests={"other.yaml": other})
        self.assertEqual(res.returncode, 0, res.stderr)


if __name__ == "__main__":
    unittest.main()
