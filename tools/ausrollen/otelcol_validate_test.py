#!/usr/bin/env python3
"""Tests for tools/ausrollen/otelcol_validate.py against the real pinned otelcol-contrib binary."""
import copy
import dataclasses
import pathlib
import subprocess
import sys
import tempfile
import unittest

import yaml

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
import otelcol_validate  # noqa: E402

HOST_CHART = ROOT / "infra/host/chart"
OBS_CHART = ROOT / "infra/host/observability"
MANIFEST = ROOT / "infra/installationen/nordwind.yaml"
HOST_VALUES = ROOT / "infra/host/chart/ci/nordwind-values.yaml"
HOST_CORE = ROOT / "infra/host/chart/ci/core-values.yaml"
HOST_SECOND = ROOT / "infra/host/chart/ci/second-values.yaml"


def _render_docs(*helm_args):
    raw = subprocess.check_output(["helm", "template", *helm_args], text=True)
    return [d for d in yaml.safe_load_all(raw) if isinstance(d, dict) and d.get("kind")]


def _render_pair(extra_files=()):
    host_args = ["host", "--namespace", "argocd", str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES)]
    for path in extra_files:
        host_args += ["-f", str(path)]
    host_docs = _render_docs(*host_args)
    app = next(d for d in host_docs if d["kind"] == "Application" and d["metadata"]["name"] == "observability")
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as tmp:
        yaml.safe_dump(app["spec"]["source"]["helm"]["valuesObject"], tmp)
        tmp.flush()
        obs_docs = _render_docs("observability", "--namespace", "observability", str(OBS_CHART), "-f", tmp.name)
    return host_docs, obs_docs


class OtelcolValidateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.binary = otelcol_validate.otelcol_binary()
        cls.tmp = tempfile.TemporaryDirectory()
        cls.fixtures = otelcol_validate.make_fixtures(pathlib.Path(cls.tmp.name))
        cls.nordwind_host, cls.nordwind_obs = _render_pair()
        cls.core_host, cls.core_obs = _render_pair(extra_files=(HOST_CORE,))
        cls.second_host, cls.second_obs = _render_pair(extra_files=(HOST_SECOND,))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def _single_config(self, docs, source):
        configs, errors = otelcol_validate.discover_configs(docs, source)
        self.assertEqual(errors, [])
        self.assertEqual(len(configs), 1, f"expected 1 collector config in {source}, got {len(configs)}")
        return configs[0]

    def test_rendered_central_and_node_configs_pass_real_validate(self):
        cases = [
            ("nordwind-host", self.nordwind_host, "otel-node", "otel-node-config", "metering.yaml"),
            ("nordwind-obs", self.nordwind_obs, "otel-collector", "otel-collector-config", "collector.yaml"),
            ("core-host", self.core_host, "otel-node", "otel-node-config", "metering.yaml"),
            ("core-obs", self.core_obs, "otel-collector", "otel-collector-config", "collector.yaml"),
            ("second-host", self.second_host, "otel-node", "otel-node-config", "metering.yaml"),
            ("second-obs", self.second_obs, "otel-collector", "otel-collector-config", "collector.yaml"),
        ]
        for label, docs, workload, cm, key in cases:
            with self.subTest(case=label):
                cfg = self._single_config(docs, label)
                self.assertEqual((cfg.workload, cfg.configmap, cfg.key), (workload, cm, key))
                errors = otelcol_validate.validate_config(cfg, self.binary, self.fixtures)
                self.assertEqual(errors, [], f"unexpected errors for {label}: {errors}")

    def test_broken_ottl_and_invalid_collector_configs_fail_real_validate(self):
        collector = self._single_config(self.nordwind_obs, "nordwind-obs")
        # 1. Exact regression that caused live CrashLoopBackOff: inferred context + nonexistent METRIC_TYPE_SUMMARY.
        old_inferred = collector.text.replace(
            "  transform/metrics:\n"
            "    error_mode: propagate\n"
            "    metric_statements:\n"
            "      - context: resource\n"
            "        statements:\n"
            "          - 'keep_keys(attributes, [\"factory\", \"cell\", \"stream\", \"task.id\", \"agent\"])'\n"
            "      - context: scope\n"
            "        statements:\n"
            "          - 'set(name, \"fabrik\")'\n"
            "          - 'set(version, \"\")'\n"
            "          - 'keep_keys(attributes, [])'\n"
            "      - context: metric\n"
            "        statements:\n"
            "          - 'set(description, \"\")'\n"
            "          - 'set(unit, \"\")'\n"
            "      - context: datapoint\n"
            "        conditions:\n"
            "          - 'metric.type != METRIC_DATA_TYPE_SUMMARY'\n"
            "        statements:\n"
            "          - 'set(exemplars, nil)'",
            "  transform/metrics:\n"
            "    error_mode: propagate\n"
            "    metric_statements:\n"
            "      - 'keep_keys(resource.attributes, [\"factory\", \"cell\", \"stream\", \"task.id\", \"agent\"])'\n"
            "      - 'set(scope.name, \"fabrik\")'\n"
            "      - 'set(scope.version, \"\")'\n"
            "      - 'keep_keys(scope.attributes, [])'\n"
            "      - 'set(metric.description, \"\")'\n"
            "      - 'set(metric.unit, \"\")'\n"
            "      - 'set(datapoint.exemplars, nil) where metric.type != METRIC_TYPE_SUMMARY'",
        )
        self.assertNotEqual(old_inferred, collector.text)
        errs = otelcol_validate.validate_config(dataclasses.replace(collector, text=old_inferred), self.binary, self.fixtures)
        self.assertTrue(errs, "expected failure for exact old broken OTTL config")
        self.assertIn("METRIC_TYPE_SUMMARY", errs[0])

        # 2. Invalid enum symbol even inside explicit context: datapoint.
        bad_enum = collector.text.replace("METRIC_DATA_TYPE_SUMMARY", "METRIC_TYPE_SUMMARY")
        self.assertNotEqual(bad_enum, collector.text)
        errs = otelcol_validate.validate_config(dataclasses.replace(collector, text=bad_enum), self.binary, self.fixtures)
        self.assertTrue(errs)
        self.assertIn("METRIC_TYPE_SUMMARY", errs[0])

        # 3. Invalid Prometheus scrape regex.
        bad_regex = collector.text.replace("regex: 'up|", "regex: '[invalid(")
        self.assertNotEqual(bad_regex, collector.text)
        errs = otelcol_validate.validate_config(dataclasses.replace(collector, text=bad_regex), self.binary, self.fixtures)
        self.assertTrue(errs)

        # 4. Typo in ServiceAccount credentials_file is refused rather than masked.
        bad_sa = collector.text.replace("serviceaccount/token", "serviceaccount/tokn")
        self.assertNotEqual(bad_sa, collector.text)
        errs = otelcol_validate.validate_config(dataclasses.replace(collector, text=bad_sa), self.binary, self.fixtures)
        self.assertTrue(errs)

        # 5. Unknown OTTL function in filter/metrics.
        bad_filter = collector.text.replace("IsMatch(", "NoSuchOttlFunc(", 1)
        self.assertNotEqual(bad_filter, collector.text)
        errs = otelcol_validate.validate_config(dataclasses.replace(collector, text=bad_filter), self.binary, self.fixtures)
        self.assertTrue(errs)

    def test_broken_otel_node_configs_fail_real_validate(self):
        node = self._single_config(self.nordwind_host, "nordwind-host")

        # 1. Broken OTTL in transform/metering.
        bad_ottl = node.text.replace(
            "set(datapoint.exemplars, nil)",
            "set(datapoint.exemplars, nil) where metric.type != METRIC_TYPE_SUMMARY",
        )
        self.assertNotEqual(bad_ottl, node.text)
        errs = otelcol_validate.validate_config(dataclasses.replace(node, text=bad_ottl), self.binary, self.fixtures)
        self.assertTrue(errs)
        self.assertIn("METRIC_TYPE_SUMMARY", errs[0])

        # 2. Invalid kubeletstats metric_groups entry.
        bad_group = node.text.replace("metric_groups: [pod, volume]", "metric_groups: [pod, bogus]")
        self.assertNotEqual(bad_group, node.text)
        errs = otelcol_validate.validate_config(dataclasses.replace(node, text=bad_group), self.binary, self.fixtures)
        self.assertTrue(errs)

        # 3. Invalid kubeletstats auth_type is refused before --set overrides run.
        bad_auth = node.text.replace("auth_type: serviceAccount", "auth_type: bogus", 1)
        self.assertNotEqual(bad_auth, node.text)
        errs = otelcol_validate.validate_config(dataclasses.replace(node, text=bad_auth), self.binary, self.fixtures)
        self.assertTrue(errs)

        # 4. Invalid k8sattributes auth_type is refused before --set overrides run.
        bad_k8s_auth = node.text.replace(
            "k8sattributes:\n    auth_type: serviceAccount",
            "k8sattributes:\n    auth_type: bogus",
        )
        self.assertNotEqual(bad_k8s_auth, node.text)
        errs = otelcol_validate.validate_config(dataclasses.replace(node, text=bad_k8s_auth), self.binary, self.fixtures)
        self.assertTrue(errs)

        # 5. Invalid kubeletstats ca_file is refused before --set overrides run.
        bad_ca = node.text.replace(
            "ca_file: /var/run/secrets/kubernetes.io/serviceaccount/ca.crt",
            "ca_file: /etc/wrong/ca.crt",
        )
        self.assertNotEqual(bad_ca, node.text)
        errs = otelcol_validate.validate_config(dataclasses.replace(node, text=bad_ca), self.binary, self.fixtures)
        self.assertTrue(errs)

        # 6. Undeclared env var referenced by config fails.
        errs = otelcol_validate.validate_config(dataclasses.replace(node, env_names=frozenset()), self.binary, self.fixtures)
        self.assertTrue(errs)
        self.assertIn("K8S_NODE_IP", errs[0])

    def test_broken_core_collector_configs_fail_real_validate(self):
        collector = self._single_config(self.core_obs, "core-obs")

        # 1. Invalid OTTL function inside transform/strip-client-stream fails real validate.
        bad_strip = collector.text.replace('delete_key(attributes, "stream")', 'no_such_func(attributes, "stream")', 1)
        self.assertNotEqual(bad_strip, collector.text)
        errs = otelcol_validate.validate_config(dataclasses.replace(collector, text=bad_strip), self.binary, self.fixtures)
        self.assertTrue(errs)
        self.assertIn("no_such_func", errs[0])

        # 2. Invalid k8sattributes/stream extract metadata field fails real validate.
        bad_meta = collector.text.replace("- k8s.namespace.name", "- k8s.not.a.real.field", 1)
        self.assertNotEqual(bad_meta, collector.text)
        errs = otelcol_validate.validate_config(dataclasses.replace(collector, text=bad_meta), self.binary, self.fixtures)
        self.assertTrue(errs)
        self.assertIn("k8s.not.a.real.field", errs[0])

        # 3. Invalid k8sattributes/stream auth_type is refused before --set override runs.
        bad_auth = collector.text.replace(
            "k8sattributes/stream:\n    auth_type: serviceAccount",
            "k8sattributes/stream:\n    auth_type: bogus",
        )
        self.assertNotEqual(bad_auth, collector.text)
        errs = otelcol_validate.validate_config(dataclasses.replace(collector, text=bad_auth), self.binary, self.fixtures)
        self.assertTrue(errs)

        # 4. Invalid OTTL inside transform/bound-core-attrs fails real validate.
        bad_bound = collector.text.replace(
            'keep_keys(attributes, ["factory", "cell", "stream", "k8s.namespace.name"])',
            'keep_keys(no_such_field, ["factory"])',
        )
        self.assertNotEqual(bad_bound, collector.text)
        errs = otelcol_validate.validate_config(dataclasses.replace(collector, text=bad_bound), self.binary, self.fixtures)
        self.assertTrue(errs)

    def test_discovery_edge_cases_and_per_file_requirement(self):
        # 1. Missing ConfigMap fails discovery.
        docs_without_cm = [d for d in self.nordwind_obs if d["kind"] != "ConfigMap"]
        _, errors = otelcol_validate.discover_configs(docs_without_cm, "missing-cm")
        self.assertTrue(errors)

        # 2. Unprojected key when configMap.items is non-empty fails discovery.
        docs_items = copy.deepcopy(self.nordwind_obs)
        deploy = next(d for d in docs_items if d["kind"] == "Deployment" and d["metadata"]["name"] == "otel-collector")
        cfg_vol = next(v for v in deploy["spec"]["template"]["spec"]["volumes"] if v["name"] == "config")
        cfg_vol["configMap"]["items"] = [{"key": "other.yaml", "path": "other.yaml"}]
        _, errors = otelcol_validate.discover_configs(docs_items, "unprojected")
        self.assertTrue(errors)
        self.assertIn("not projected", errors[0])

        # 3. subPath file mount resolves cleanly.
        docs_sub = copy.deepcopy(self.nordwind_obs)
        deploy = next(d for d in docs_sub if d["kind"] == "Deployment" and d["metadata"]["name"] == "otel-collector")
        mount = next(m for m in deploy["spec"]["template"]["spec"]["containers"][0]["volumeMounts"] if m["name"] == "config")
        mount["mountPath"] = "/etc/observability/collector.yaml"
        mount["subPath"] = "collector.yaml"
        found, errors = otelcol_validate.discover_configs(docs_sub, "subpath")
        self.assertEqual(errors, [])
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].key, "collector.yaml")

        # 4. A manifest file with zero collector configs fails even when paired with a valid manifest file.
        with tempfile.TemporaryDirectory() as td:
            valid_file = pathlib.Path(td) / "valid.yaml"
            valid_file.write_text(yaml.safe_dump_all(self.nordwind_obs), encoding="utf-8")
            empty_file = pathlib.Path(td) / "empty.yaml"
            empty_file.write_text("apiVersion: v1\nkind: Namespace\nmetadata:\n  name: demo\n", encoding="utf-8")
            _, errors = otelcol_validate.validate_manifests([str(valid_file), str(empty_file)], binary=self.binary)
            self.assertTrue(any("found zero collector configs" in e for e in errors), f"expected zero-config error, got {errors}")


if __name__ == "__main__":
    unittest.main()
