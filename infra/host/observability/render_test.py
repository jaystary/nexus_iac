#!/usr/bin/env python3
"""Offline checks of infra/host/observability: Mimir ruler, Alloy sync, RBAC, NetworkPolicies and removed components."""
import copy
import functools
import json
import pathlib
import re
import subprocess
import tempfile
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[3]
OBS_CHART = ROOT / "infra/host/observability"
HOST_CHART = ROOT / "infra/host/chart"
MANIFEST = ROOT / "infra/installationen/nordwind.yaml"
HOST_VALUES = ROOT / "infra/host/chart/ci/nordwind-values.yaml"
HOST_SECOND = ROOT / "infra/host/chart/ci/second-values.yaml"
IMAGES = ROOT / "infra/spiegel/images.txt"
UPSTREAM = OBS_CHART / "upstream.json"


def run_helm(*args, check=True):
    return subprocess.run(["helm", *args], check=check, capture_output=True, text=True)


def helm_docs(*args):
    out = run_helm(*args).stdout
    return [doc for doc in yaml.safe_load_all(out) if isinstance(doc, dict) and doc.get("kind")]


@functools.lru_cache(maxsize=4)
def _observability_values_cached(extra_files):
    args = ["template", "host", "--namespace", "argocd", str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES)]
    for path in extra_files:
        args += ["-f", str(path)]
    raw = run_helm(*args).stdout
    # Skip large CRD documents so parsing stays fast while still reading the host chart's real Application valuesObject.
    apps = [
        yaml.safe_load(chunk)
        for chunk in re.split(r"(?m)^---\s*$", raw)
        if "kind: Application" in chunk and "name: observability" in chunk
    ]
    apps = [d for d in apps if isinstance(d, dict) and d.get("kind") == "Application" and d["metadata"]["name"] == "observability"]
    assert len(apps) == 1, f"expected one observability Application, got {len(apps)}"
    return apps[0]["spec"]["source"]["helm"]["valuesObject"]


def observability_values(extra_files=()):
    return copy.deepcopy(_observability_values_cached(tuple(extra_files)))


def render_observability(overrides=None, remove_keys=(), namespace="observability", extra_files=()):
    values = observability_values(extra_files=extra_files)
    for key in remove_keys:
        values.pop(key, None)
    if overrides:
        values.update(overrides)
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as tmp:
        yaml.safe_dump(values, tmp)
        tmp.flush()
        return helm_docs("template", "observability", "--namespace", namespace, str(OBS_CHART), "-f", tmp.name)


def try_render_observability(overrides=None, remove_keys=(), namespace="observability"):
    values = observability_values()
    for key in remove_keys:
        values.pop(key, None)
    if overrides:
        values.update(overrides)
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as tmp:
        yaml.safe_dump(values, tmp)
        tmp.flush()
        return run_helm("template", "observability", "--namespace", namespace, str(OBS_CHART), "-f", tmp.name, check=False)


def by_kind_name(docs):
    return {(d["kind"], d["metadata"]["name"]): d for d in docs}


class ObservabilityRenderTest(unittest.TestCase):
    def test_mimir_ruler_and_storage(self):
        docs = render_observability()
        objs = by_kind_name(docs)

        mimir_cfg = yaml.safe_load(objs[("ConfigMap", "mimir-config")]["data"]["mimir.yaml"])
        self.assertEqual(mimir_cfg["target"], "all")
        self.assertIs(mimir_cfg["multitenancy_enabled"], False)
        self.assertEqual(mimir_cfg["server"]["http_listen_port"], 9009)
        self.assertEqual(mimir_cfg["server"]["tls_min_version"], "VersionTLS13")
        self.assertIs(mimir_cfg["ruler"]["enable_api"], True)
        self.assertEqual(mimir_cfg["ruler"]["ring"]["kvstore"]["store"], "inmemory")
        self.assertEqual(mimir_cfg["ruler"]["ring"]["instance_addr"], "127.0.0.1")
        self.assertEqual(mimir_cfg["ruler_storage"]["backend"], "filesystem")
        self.assertEqual(mimir_cfg["ruler_storage"]["filesystem"]["dir"], "/var/lib/observability/rules")
        self.assertNotIn("ruler_alertmanager_client_config", mimir_cfg["limits"])

        pvcs = [d for d in docs if d["kind"] == "PersistentVolumeClaim"]
        self.assertEqual([p["metadata"]["name"] for p in pvcs], ["mimir-data"])
        self.assertEqual(pvcs[0]["spec"]["storageClassName"], "gp3-retain")
        self.assertEqual(pvcs[0]["metadata"]["annotations"]["helm.sh/resource-policy"], "keep")

        mimir_cert = objs[("Certificate", "mimir-tls")]
        self.assertEqual(mimir_cert["spec"]["dnsNames"], ["mimir.observability.svc.cluster.local"])

    def test_collector_scrapes_and_writes_mimir(self):
        objs = by_kind_name(render_observability())
        cfg = yaml.safe_load(objs[("ConfigMap", "otel-collector-config")]["data"]["collector.yaml"])
        scrapes = {s["job_name"]: s for s in cfg["receivers"]["prometheus"]["config"]["scrape_configs"]}
        self.assertEqual(scrapes["observability"]["static_configs"][0]["targets"], ["mimir.observability.svc.cluster.local:9009"])
        self.assertEqual(scrapes["collector"]["static_configs"][0]["targets"], ["127.0.0.1:8888"])
        self.assertIn("up", scrapes["observability"]["metric_relabel_configs"][0]["regex"])
        rw = cfg["exporters"]["prometheus_remote_write/mimir"]["http"]
        self.assertEqual(rw["endpoint"], "https://mimir.observability.svc.cluster.local:9009/api/v1/push")
        self.assertEqual(rw["tls"]["min_version"], "1.3")
        self.assertEqual(list(cfg["service"]["pipelines"].keys()), ["metrics"])

    def test_alloy_config_rbac_and_hardening(self):
        docs = render_observability()
        objs = by_kind_name(docs)

        alloy_cfg = objs[("ConfigMap", "alloy-config")]["data"]["alloy.alloy"]
        alloy_body = "\n".join(l for l in alloy_cfg.splitlines() if not l.lstrip().startswith("//"))
        self.assertIn('mimir.rules.kubernetes "host"', alloy_body)
        self.assertIn('address                = "https://mimir.observability.svc.cluster.local:9009"', alloy_body)
        self.assertIn('prometheus_http_prefix = "/prometheus"', alloy_body)
        self.assertIn('ca_file     = "/run/observability-tls/ca.crt"', alloy_body)
        self.assertIn('min_version = "TLS13"', alloy_body)
        self.assertNotIn("tenant_id", alloy_body)
        self.assertRegex(
            alloy_body,
            r'rule_selector\s*\{\s*match_labels\s*=\s*\{\s*"app\.kubernetes\.io/part-of"\s*=\s*"workspace-layer",?\s*\}\s*\}',
        )
        self.assertNotIn("rule_namespace_selector", alloy_body)

        role = objs[("ClusterRole", "observability-alloy")]
        expected_rules = [
            {"apiGroups": [""], "resources": ["namespaces"], "verbs": ["get", "list", "watch"]},
            {"apiGroups": ["monitoring.coreos.com"], "resources": ["prometheusrules"], "verbs": ["get", "list", "watch"]},
        ]
        self.assertEqual(role["rules"], expected_rules)
        binding = objs[("ClusterRoleBinding", "observability-alloy")]
        self.assertEqual(binding["roleRef"]["name"], "observability-alloy")
        self.assertEqual(binding["subjects"], [{"kind": "ServiceAccount", "name": "alloy", "namespace": "observability"}])

        deploy = objs[("Deployment", "alloy")]
        pod_spec = deploy["spec"]["template"]["spec"]
        self.assertEqual(deploy["spec"]["replicas"], 1)
        self.assertEqual(pod_spec["serviceAccountName"], "alloy")
        self.assertIs(pod_spec["automountServiceAccountToken"], True)
        self.assertIs(pod_spec["securityContext"]["runAsNonRoot"], True)
        self.assertEqual(pod_spec["securityContext"]["runAsUser"], 473)
        container = pod_spec["containers"][0]
        self.assertIn("--disable-reporting", container["args"])
        self.assertIs(container["securityContext"]["readOnlyRootFilesystem"], True)
        self.assertIs(container["securityContext"]["allowPrivilegeEscalation"], False)
        self.assertEqual(container["securityContext"]["capabilities"]["drop"], ["ALL"])
        tls_vol = next(v for v in pod_spec["volumes"] if v["name"] == "tls")
        self.assertEqual(tls_vol["secret"]["secretName"], "mimir-tls")
        self.assertEqual(tls_vol["secret"]["items"], [{"key": "ca.crt", "path": "ca.crt"}])

        # Collector and Mimir mount no Kubernetes API token.
        for name in ("otel-collector", "mimir"):
            self.assertIs(objs[("Deployment", name)]["spec"]["template"]["spec"]["automountServiceAccountToken"], False)

    def test_network_policies_default_and_custom_controller(self):
        docs = render_observability()
        objs = by_kind_name(docs)

        dns_np = objs[("NetworkPolicy", "observability-dns")]
        self.assertIn({"ipBlock": {"cidr": "172.20.0.10/32"}}, dns_np["spec"]["egress"][0]["to"])

        mimir_ingress_nps = [
            d["metadata"]["name"]
            for d in docs
            if d["kind"] == "NetworkPolicy"
            and d["spec"].get("podSelector", {}).get("matchLabels", {}).get("app.kubernetes.io/name") == "mimir"
            and "Ingress" in d["spec"].get("policyTypes", [])
        ]
        self.assertEqual(mimir_ingress_nps, ["mimir-clients"])

        mimir_np = objs[("NetworkPolicy", "mimir-clients")]
        self.assertEqual(mimir_np["spec"]["policyTypes"], ["Ingress"])
        self.assertNotIn("egress", mimir_np["spec"])
        self.assertEqual(
            mimir_np["spec"]["ingress"],
            [{
                "from": [
                    {"podSelector": {"matchLabels": {"app.kubernetes.io/name": "otel-collector"}}},
                    {"podSelector": {"matchLabels": {"app.kubernetes.io/name": "alloy"}}},
                    {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "ws-ctrl"}}},
                ],
                "ports": [{"protocol": "TCP", "port": 9009}],
            }],
        )

        # Verify host-chart Mimir ingress policies allow only otel-node on TCP 9009.
        host_raw = run_helm("template", "host", "--namespace", "argocd", str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES)).stdout
        host_mimir_nps = [
            yaml.safe_load(chunk)
            for chunk in re.split(r"(?m)^---\s*$", host_raw)
            if "kind: NetworkPolicy" in chunk and "app.kubernetes.io/name: mimir" in chunk
        ]
        host_mimir_ingress = [
            d for d in host_mimir_nps
            if isinstance(d, dict)
            and d.get("kind") == "NetworkPolicy"
            and d["spec"].get("podSelector", {}).get("matchLabels", {}).get("app.kubernetes.io/name") == "mimir"
            and "Ingress" in d["spec"].get("policyTypes", [])
        ]
        self.assertEqual([d["metadata"]["name"] for d in host_mimir_ingress], ["mimir-otel-node"])
        self.assertEqual(
            host_mimir_ingress[0]["spec"]["ingress"],
            [{
                "from": [{"podSelector": {"matchLabels": {"app.kubernetes.io/name": "otel-node"}}}],
                "ports": [{"protocol": "TCP", "port": 9009}],
            }],
        )

        alloy_np = objs[("NetworkPolicy", "alloy-ruler")]
        self.assertEqual(alloy_np["spec"]["policyTypes"], ["Egress"])
        egress = alloy_np["spec"]["egress"]
        self.assertEqual(egress[0]["to"], [{"podSelector": {"matchLabels": {"app.kubernetes.io/name": "mimir"}}}])
        self.assertEqual(egress[0]["ports"], [{"protocol": "TCP", "port": 9009}])
        self.assertIn({"ipBlock": {"cidr": "10.61.0.0/16"}}, egress[1]["to"])
        self.assertIn({"ipBlock": {"cidr": "172.20.0.1/32"}}, egress[1]["to"])
        self.assertEqual(egress[1]["ports"], [{"protocol": "TCP", "port": 443}])

        # Fallback default controllerNamespace when omitted from valuesObject.
        default_objs = by_kind_name(render_observability(remove_keys=("controllerNamespace",)))
        default_peers = default_objs[("NetworkPolicy", "mimir-clients")]["spec"]["ingress"][0]["from"]
        self.assertIn({"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "workspace-controller"}}}, default_peers)

        custom_objs = by_kind_name(render_observability({"controllerNamespace": "custom-ctrl"}))
        custom_peers = custom_objs[("NetworkPolicy", "mimir-clients")]["spec"]["ingress"][0]["from"]
        self.assertIn({"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "custom-ctrl"}}}, custom_peers)

    def test_alert_receiver_scoping_and_tls(self):
        # External HTTPS (default port 443): ipBlock excludes link-local/IMDS, VPC, and Service CIDRs.
        https_objs = by_kind_name(render_observability({"alertReceiver": "https://alertmanager.example.org/alertmanager"}))
        mimir_https = yaml.safe_load(https_objs[("ConfigMap", "mimir-config")]["data"]["mimir.yaml"])
        am_https = mimir_https["limits"]["ruler_alertmanager_client_config"]
        self.assertEqual(am_https["alertmanager_url"], "https://alertmanager.example.org/alertmanager")
        self.assertNotIn("tls_enabled", am_https)
        self.assertNotIn("tls_ca_path", am_https)
        np_https = https_objs[("NetworkPolicy", "mimir-clients")]["spec"]
        self.assertEqual(np_https["policyTypes"], ["Ingress", "Egress"])
        self.assertEqual(np_https["egress"], [{
            "to": [{"ipBlock": {"cidr": "0.0.0.0/0", "except": ["169.254.0.0/16", "10.61.0.0/16", "172.20.0.0/16"]}}],
            "ports": [{"protocol": "TCP", "port": 443}],
        }])

        # External HTTPS explicit port 8443.
        https_port = by_kind_name(render_observability({"alertReceiver": "https://alertmanager.example.org:8443/alerts"}))
        self.assertEqual(https_port[("NetworkPolicy", "mimir-clients")]["spec"]["egress"][0]["ports"], [{"protocol": "TCP", "port": 8443}])

        # In-cluster HTTP short form: Service port 80, explicit backend pod targetPort 9093.
        http_short = by_kind_name(render_observability({
            "alertReceiver": "http://alertmanager.monitoring.svc",
            "alertReceiverTargetPort": 9093,
        }))
        am_http_short = yaml.safe_load(http_short[("ConfigMap", "mimir-config")]["data"]["mimir.yaml"])["limits"]["ruler_alertmanager_client_config"]
        self.assertIs(am_http_short["tls_enabled"], False)
        self.assertNotIn("tls_ca_path", am_http_short)
        self.assertEqual(http_short[("NetworkPolicy", "mimir-clients")]["spec"]["egress"], [{
            "to": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "monitoring"}}}],
            "ports": [{"protocol": "TCP", "port": 9093}],
        }])

        # In-cluster HTTP FQDN with explicit pod targetPort 9093.
        http_objs = by_kind_name(render_observability({
            "alertReceiver": "http://alertmanager.monitoring.svc.cluster.local:9093",
            "alertReceiverTargetPort": 9093,
        }))
        am_http = yaml.safe_load(http_objs[("ConfigMap", "mimir-config")]["data"]["mimir.yaml"])["limits"]["ruler_alertmanager_client_config"]
        self.assertIs(am_http["tls_enabled"], False)
        self.assertEqual(http_objs[("NetworkPolicy", "mimir-clients")]["spec"]["egress"], [{
            "to": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "monitoring"}}}],
            "ports": [{"protocol": "TCP", "port": 9093}],
        }])

        # In-cluster observability HTTPS short form: gets observability-ca and opens explicit targetPort.
        obs_short = by_kind_name(render_observability({
            "alertReceiver": "https://alertmanager.observability.svc",
            "alertReceiverTargetPort": 9093,
        }))
        am_obs_short = yaml.safe_load(obs_short[("ConfigMap", "mimir-config")]["data"]["mimir.yaml"])["limits"]["ruler_alertmanager_client_config"]
        self.assertEqual(am_obs_short["tls_ca_path"], "/run/observability-tls/ca.crt")
        self.assertNotIn("tls_enabled", am_obs_short)
        self.assertEqual(obs_short[("NetworkPolicy", "mimir-clients")]["spec"]["egress"], [{
            "to": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "observability"}}}],
            "ports": [{"protocol": "TCP", "port": 9093}],
        }])

        # In-cluster observability HTTPS FQDN: uses observability-ca and scopes egress to observability.
        obs_https = by_kind_name(render_observability({
            "alertReceiver": "https://alertmanager.observability.svc.cluster.local:9093",
            "alertReceiverTargetPort": 9093,
        }))
        am_obs = yaml.safe_load(obs_https[("ConfigMap", "mimir-config")]["data"]["mimir.yaml"])["limits"]["ruler_alertmanager_client_config"]
        self.assertEqual(am_obs["tls_ca_path"], "/run/observability-tls/ca.crt")
        self.assertNotIn("tls_enabled", am_obs)
        self.assertEqual(obs_https[("NetworkPolicy", "mimir-clients")]["spec"]["egress"], [{
            "to": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "observability"}}}],
            "ports": [{"protocol": "TCP", "port": 9093}],
        }])

        # Host chart forwards spec.observability.alertReceiverTargetPort to the observability Application.
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as overlay:
            yaml.safe_dump({
                "spec": {
                    "observability": {
                        "alertReceiver": "https://alertmanager.observability.svc",
                        "alertReceiverTargetPort": 9093,
                    }
                }
            }, overlay)
            overlay.flush()
            forwarded = observability_values(extra_files=(overlay.name,))
        self.assertEqual(forwarded["alertReceiver"], "https://alertmanager.observability.svc")
        self.assertEqual(forwarded["alertReceiverTargetPort"], 9093)

    def test_second_installation_end_to_end(self):
        docs = render_observability(extra_files=(HOST_SECOND,))
        objs = by_kind_name(docs)
        rendered_text = "\n".join(yaml.safe_dump(d) for d in docs)
        self.assertNotIn("nordwind", rendered_text)
        # wegwerf: true omits helm.sh/resource-policy: keep on mimir-data PVC.
        pvc = objs[("PersistentVolumeClaim", "mimir-data")]
        self.assertNotIn("annotations", pvc["metadata"])
        mimir_np = objs[("NetworkPolicy", "mimir-clients")]["spec"]
        self.assertIn({"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "suedwind-controller"}}}, mimir_np["ingress"][0]["from"])
        self.assertEqual(mimir_np["egress"][0]["to"][0]["ipBlock"]["except"], ["169.254.0.0/16", "10.62.0.0/16", "172.20.0.0/16"])
        mimir_cfg = yaml.safe_load(objs[("ConfigMap", "mimir-config")]["data"]["mimir.yaml"])
        self.assertEqual(
            mimir_cfg["limits"]["ruler_alertmanager_client_config"]["alertmanager_url"],
            "https://alertmanager.suedwind.example.org/alertmanager",
        )

    def test_enable_runtime_false_and_negative_gates(self):
        docs = render_observability(
            overrides={"enableRuntime": False},
            remove_keys=("serviceCidr", "vpcCidr", "kubernetesApi", "kubeDns"),
        )
        self.assertEqual([d["spec"]["replicas"] for d in docs if d["kind"] == "Deployment"], [0, 0, 0])
        self.assertEqual([d for d in docs if d["kind"] in ("PersistentVolumeClaim", "Certificate", "Issuer")], [])

        bad_cases = [
            ({"alertReceiver": "https://alertmanager.example.org:65536/alerts"}, (), "observability"),
            ({"alertReceiver": "https://a..b/alerts"}, (), "observability"),
            ({"alertReceiver": "http://alertmanager.monitoring.svc"}, (), "observability"),
            ({"alertReceiver": "http://alertmanager.monitoring.svc.cluster.local:9093"}, (), "observability"),
            ({"alertReceiver": "https://alertmanager.observability.svc"}, (), "observability"),
            ({"alertReceiver": "https://bad.svc", "alertReceiverTargetPort": 9093}, (), "observability"),
            ({"alertReceiver": "https://alertmanager.example.org/alerts", "alertReceiverTargetPort": 443}, (), "observability"),
            ({"alertReceiverTargetPort": 9093}, (), "observability"),
            ({"alertReceiver": "http://alertmanager.monitoring.svc", "alertReceiverTargetPort": 0}, (), "observability"),
            ({"alertReceiver": "http://alertmanager.monitoring.svc", "alertReceiverTargetPort": 65536}, (), "observability"),
            ({"serviceCidr": "not-a-cidr"}, (), "observability"),
            ({}, ("vpcCidr",), "observability"),
            ({}, ("kubernetesApi",), "observability"),
            ({}, ("kubeDns",), "observability"),
            ({}, (), "wrong-namespace"),
        ]
        for overrides, remove_keys, ns in bad_cases:
            res = try_render_observability(overrides=overrides, remove_keys=remove_keys, namespace=ns)
            self.assertNotEqual(res.returncode, 0, f"expected failure for overrides={overrides} remove={remove_keys} ns={ns}")

    def test_removed_components_absent(self):
        docs = render_observability()
        deployments = sorted(d["metadata"]["name"] for d in docs if d["kind"] == "Deployment")
        services = sorted(d["metadata"]["name"] for d in docs if d["kind"] == "Service")
        certs = sorted(d["metadata"]["name"] for d in docs if d["kind"] == "Certificate")
        self.assertEqual(deployments, ["alloy", "mimir", "otel-collector"])
        self.assertEqual(services, ["mimir", "otel-collector"])
        self.assertEqual(certs, ["mimir-tls", "observability-ca", "otel-collector-tls"])

        forbidden = re.compile(r"\b(loki|tempo|dashboard)\b|grafana(?!/mimir|/alloy)", re.IGNORECASE)
        for doc in docs:
            text = yaml.safe_dump(doc)
            match = forbidden.search(text)
            if match is not None:
                self.fail(f"removed component reference {match.group(0)!r} in {doc['kind']}/{doc['metadata']['name']}")

    def test_upstream_pins_match_catalog_and_deployments(self):
        pins = json.loads(UPSTREAM.read_text(encoding="utf-8"))
        self.assertEqual(set(pins["components"].keys()), {"alloy", "collector", "mimir"})
        catalog = {
            line.strip()
            for line in IMAGES.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        }
        for name, meta in pins["components"].items():
            repo, digest = meta["source"].split("@", 1)
            expected = f"{repo}:{meta['version']}@{digest}"
            self.assertIn(expected, catalog, f"upstream.json component {name} missing from images.txt")

        values = observability_values()
        objs = by_kind_name(render_observability())
        for comp, deploy_name in (("alloy", "alloy"), ("collector", "otel-collector"), ("mimir", "mimir")):
            meta = pins["components"][comp]
            expected_image = f"{values['registry']}/{meta['ecr_repository']}@{meta['arm64_digest']}"
            actual_image = objs[("Deployment", deploy_name)]["spec"]["template"]["spec"]["containers"][0]["image"]
            self.assertEqual(actual_image, expected_image)


if __name__ == "__main__":
    unittest.main()
