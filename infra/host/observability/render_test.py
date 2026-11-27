#!/usr/bin/env python3
"""Offline checks of infra/host/observability: RBAC, NetworkPolicies, CiliumNetworkPolicies, Argo CD ingress, negative gates, and pins."""
import copy
import functools
import json
import pathlib
import re
import subprocess
import tempfile
import unittest
from dataclasses import dataclass

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[3]
OBS_CHART = ROOT / "infra/host/observability"
HOST_CHART = ROOT / "infra/host/chart"
MANIFEST = ROOT / "infra/installationen/nordwind.yaml"
HOST_VALUES = ROOT / "infra/host/chart/ci/nordwind-values.yaml"
HOST_SECOND = ROOT / "infra/host/chart/ci/second-values.yaml"
IMAGES = ROOT / "infra/spiegel/images.txt"
UPSTREAM = OBS_CHART / "upstream.json"
CELL_ADDONS_MAIN = ROOT / "infra/cell-addons/main.tf"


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


def rbac_findings(docs):
    """Verify every rendered RBAC role is read-only least-privilege and every binding targets a rendered role in scope."""
    out = []
    service_accounts = {
        (d["metadata"].get("namespace"), d["metadata"]["name"])
        for d in docs
        if d.get("kind") == "ServiceAccount"
    }
    cluster_roles = {d["metadata"]["name"]: d for d in docs if d.get("kind") == "ClusterRole"}
    roles = {
        (d["metadata"].get("namespace"), d["metadata"]["name"]): d
        for d in docs
        if d.get("kind") == "Role"
    }

    for doc in docs:
        kind = doc.get("kind")
        meta = doc.get("metadata") or {}
        where = f"{kind} {meta.get('namespace', '')}/{meta.get('name')}"
        if kind in ("ClusterRole", "Role"):
            if doc.get("aggregationRule") is not None:
                out.append(f"{where}: aggregationRule is forbidden on least-privilege roles")
            rules = doc.get("rules") or []
            if not rules:
                out.append(f"{where}: empty rules")
            for rule in rules:
                verbs = set(rule.get("verbs") or [])
                if not verbs or not verbs.issubset({"get", "list", "watch"}):
                    out.append(f"{where}: non-readonly verb in {rule}")
                for field in ("apiGroups", "resources", "resourceNames", "nonResourceURLs"):
                    if any("*" in str(v) for v in (rule.get(field) or [])):
                        out.append(f"{where}: wildcard in {field}: {rule}")
                if "secrets" in (rule.get("resources") or []):
                    out.append(f"{where}: grants secrets access: {rule}")
                if "nodes/proxy" in (rule.get("resources") or []):
                    out.append(f"{where}: grants nodes/proxy access: {rule}")
        elif kind in ("ClusterRoleBinding", "RoleBinding"):
            ref = doc.get("roleRef") or {}
            if ref.get("apiGroup") != "rbac.authorization.k8s.io":
                out.append(f"{where}: unexpected roleRef.apiGroup {ref.get('apiGroup')!r}")
            ref_kind, ref_name = ref.get("kind"), ref.get("name")
            if kind == "ClusterRoleBinding":
                if ref_kind != "ClusterRole":
                    out.append(f"{where}: ClusterRoleBinding roleRef.kind must be ClusterRole, got {ref_kind!r}")
                elif ref_name not in cluster_roles:
                    out.append(f"{where}: binds unlisted ClusterRole {ref_name!r}")
            else:
                ns = meta.get("namespace")
                if not ns:
                    out.append(f"{where}: RoleBinding missing namespace")
                elif ref_kind == "Role":
                    if (ns, ref_name) not in roles:
                        out.append(f"{where}: binds Role {ref_name!r} not rendered in namespace {ns!r}")
                elif ref_kind == "ClusterRole":
                    if ref_name not in cluster_roles:
                        out.append(f"{where}: binds unlisted ClusterRole {ref_name!r}")
                else:
                    out.append(f"{where}: unexpected RoleBinding roleRef.kind {ref_kind!r}")
            subjects = doc.get("subjects") or []
            if not subjects:
                out.append(f"{where}: empty subjects")
            for subj in subjects:
                if subj.get("kind") != "ServiceAccount" or (subj.get("namespace"), subj.get("name")) not in service_accounts:
                    out.append(f"{where}: subject {subj} is not a rendered observability ServiceAccount")
    return out


@dataclass(frozen=True)
class HclExpr:
    op: str
    args: tuple


_HCL_TOKEN = re.compile(
    r"(?P<WS>[ \t\r\n]+)"
    r"|(?P<COMMENT>(?:#|//)[^\n]*|/\*[\s\S]*?\*/)"
    r"|(?P<OP>!=|==|&&|\|\|)"
    r"|(?P<PUNCT>[{}\[\]()=,.:?!])"
    r"|(?P<INT>[0-9]+)"
    r"|(?P<ID>[A-Za-z_][A-Za-z0-9_-]*)"
)


def _hcl_tokens(text):
    """Lazily yield HCL tokens (strips comments; parses strings with nested ${...} interpolations)."""
    i, n = 0, len(text)
    while i < n:
        if text[i] == '"':
            i += 1
            buf = []
            while i < n and text[i] != '"':
                if text[i] == "\\" and i + 1 < n:
                    buf.append({"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\"}.get(text[i + 1], "\\" + text[i + 1]))
                    i += 2
                elif text.startswith("${", i):
                    depth, start, i = 1, i, i + 2
                    while i < n and depth > 0:
                        if text[i] == '"':
                            i += 1
                            while i < n and text[i] != '"':
                                i += 2 if text[i] == "\\" else 1
                            i += 1
                        else:
                            depth += (text[i] == "{") - (text[i] == "}")
                            i += 1
                    buf.append(text[start:i])
                else:
                    buf.append(text[i])
                    i += 1
            if i >= n or text[i] != '"':
                raise ValueError("unterminated HCL string literal")
            i += 1
            yield ("STR", "".join(buf))
            continue
        m = _HCL_TOKEN.match(text, i)
        if not m:
            raise ValueError(f"unexpected HCL character {text[i]!r} at offset {i}")
        kind, val = m.lastgroup, m.group()
        i = m.end()
        if kind in ("WS", "COMMENT"):
            continue
        yield (val if kind in ("OP", "PUNCT") else kind, int(val) if kind == "INT" else val)
    yield ("EOF", None)


class _HclParser:
    def __init__(self, stream):
        self._stream = iter(stream)
        self._cur = next(self._stream)

    def peek(self):
        return self._cur

    def eat(self, expected=None):
        tok = self._cur
        if expected is not None and tok[0] != expected:
            raise ValueError(f"expected {expected!r}, got {tok!r}")
        if tok[0] != "EOF":
            self._cur = next(self._stream)
        return tok

    def parse_expr(self):
        expr = self._binop(("||",), lambda: self._binop(("&&",), lambda: self._binop(("==", "!="), self._unary)))
        if self.peek()[0] == "?":
            self.eat("?")
            t = self.parse_expr()
            self.eat(":")
            return HclExpr("?:", (expr, t, self.parse_expr()))
        return expr

    def _binop(self, ops, sub):
        left = sub()
        while self.peek()[0] in ops:
            op = self.eat()[0]
            left = HclExpr(op, (left, sub()))
        return left

    def _unary(self):
        if self.peek()[0] == "!":
            self.eat("!")
            return HclExpr("!", (self._unary(),))
        kind, val = self.peek()
        if kind == "{":
            self.eat("{")
            obj = {}
            while self.peek()[0] != "}":
                k_kind, key = self.peek()
                if k_kind not in ("ID", "STR"):
                    raise ValueError(f"expected HCL object key, got {self.peek()!r}")
                self.eat()
                self.eat("=")
                obj[key] = self.parse_expr()
                if self.peek()[0] == ",":
                    self.eat(",")
            self.eat("}")
            return obj
        if kind == "[":
            self.eat("[")
            items = []
            while self.peek()[0] != "]":
                items.append(self.parse_expr())
                if self.peek()[0] == ",":
                    self.eat(",")
            self.eat("]")
            return items
        if kind == "(":
            self.eat("(")
            expr = self.parse_expr()
            self.eat(")")
            return expr
        if kind in ("STR", "INT"):
            return self.eat()[1]
        if kind == "ID":
            self.eat()
            if val in ("true", "false", "null"):
                return {"true": True, "false": False, "null": None}[val]
            if self.peek()[0] == "(":
                self.eat("(")
                args = []
                while self.peek()[0] != ")":
                    args.append(self.parse_expr())
                    if self.peek()[0] == ",":
                        self.eat(",")
                self.eat(")")
                return HclExpr(f"call:{val}", tuple(args))
            parts = [val]
            while self.peek()[0] == ".":
                self.eat(".")
                parts.append(str(self.eat("ID")[1]))
            return HclExpr("ref", (".".join(parts),))
        raise ValueError(f"unexpected HCL token {self.peek()!r}")


def decode_argocd_helm_values(tf_text):
    """Decode the HCL object passed to jsonencode(...) in local.values of infra/cell-addons/main.tf."""
    match = re.search(r"(?m)^\s*values\s*=\s*\[jsonencode\(", tf_text)
    if not match:
        raise ValueError("could not find values = [jsonencode(...) in infra/cell-addons/main.tf")
    parser = _HclParser(_hcl_tokens(tf_text[match.end() :]))
    decoded = parser.parse_expr()
    parser.eat(")")
    # Do not pull the next token after ']', so unrelated HCL later in main.tf is never scanned.
    if parser.peek()[0] != "]":
        raise ValueError(f"expected ']' closing local.values, got {parser.peek()!r}")
    if not isinstance(decoded, dict):
        raise ValueError(f"expected HCL object for Argo CD values, got {type(decoded).__name__}")
    return decoded


EXPECTED_ARGOCD_INGRESS_POLICIES = {
    "argocd-default-deny-ingress": {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {"name": "argocd-default-deny-ingress", "namespace": "argocd"},
        "spec": {"podSelector": {}, "policyTypes": ["Ingress"]},
    },
    "argocd-application-controller-ingress": {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {"name": "argocd-application-controller-ingress", "namespace": "argocd"},
        "spec": {
            "podSelector": {"matchLabels": {"app.kubernetes.io/name": "argocd-application-controller"}},
            "policyTypes": ["Ingress"],
            "ingress": [{
                "from": [{
                    "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "observability"}},
                    "podSelector": {"matchLabels": {"app.kubernetes.io/name": "otel-collector"}},
                }],
                "ports": [{"protocol": "TCP", "port": 8082}],
            }],
        },
    },
    "argocd-repo-server-ingress": {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {"name": "argocd-repo-server-ingress", "namespace": "argocd"},
        "spec": {
            "podSelector": {"matchLabels": {"app.kubernetes.io/name": "argocd-repo-server"}},
            "policyTypes": ["Ingress"],
            "ingress": [{
                "from": [
                    {"podSelector": {"matchLabels": {"app.kubernetes.io/name": "argocd-application-controller"}}},
                    {"podSelector": {"matchLabels": {"app.kubernetes.io/name": "argocd-applicationset-controller"}}},
                ],
                "ports": [{"protocol": "TCP", "port": 8081}],
            }],
        },
    },
    "argocd-redis-ingress": {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {"name": "argocd-redis-ingress", "namespace": "argocd"},
        "spec": {
            "podSelector": {"matchLabels": {"app.kubernetes.io/name": "argocd-redis"}},
            "policyTypes": ["Ingress"],
            "ingress": [{
                "from": [
                    {"podSelector": {"matchLabels": {"app.kubernetes.io/name": "argocd-repo-server"}}},
                    {"podSelector": {"matchLabels": {"app.kubernetes.io/name": "argocd-application-controller"}}},
                ],
                "ports": [{"protocol": "TCP", "port": 6379}],
            }],
        },
    },
}


def argocd_ingress_findings(values):
    """Validate decoded Argo CD Helm values: chart networkPolicy kept off, metrics enabled, exact ingress policies."""
    out = []
    global_cfg = values.get("global")
    if not isinstance(global_cfg, dict):
        out.append(f"global must be a map, got {global_cfg!r}")
    else:
        np_cfg = global_cfg.get("networkPolicy")
        if np_cfg is not None and (not isinstance(np_cfg, dict) or np_cfg.get("create") is not False):
            out.append(f"global.networkPolicy.create must stay off, got {np_cfg!r}")

    def _walk_controller_maps(node):
        if isinstance(node, dict):
            yield node
        elif isinstance(node, HclExpr) and node.op == "?:":
            yield from _walk_controller_maps(node.args[1])
            yield from _walk_controller_maps(node.args[2])
        elif node is not None:
            out.append(f"unparsed controller merge argument: {node!r}")

    controller = values.get("controller")
    controller_base = None
    if isinstance(controller, dict):
        controller_base = controller
    elif isinstance(controller, HclExpr) and controller.op == "call:merge" and controller.args and isinstance(controller.args[0], dict):
        controller_base = controller.args[0]
        for extra_arg in controller.args[1:]:
            for branch in _walk_controller_maps(extra_arg):
                if "metrics" in branch:
                    out.append(f"controller merge branch overrides metrics: {branch['metrics']!r}")
    expected_metrics = {"enabled": True, "serviceMonitor": {"enabled": False}, "rules": {"enabled": False}}
    if not controller_base or controller_base.get("metrics") != expected_metrics:
        out.append(f"controller.metrics mismatch: got {None if not controller_base else controller_base.get('metrics')!r}")

    extra = values.get("extraObjects")
    if not isinstance(extra, list):
        return out + [f"extraObjects must be a list of decoded manifests, got {type(extra).__name__}"]
    ingress_policies = {}
    for idx, obj in enumerate(extra):
        if not isinstance(obj, dict) or not isinstance(obj.get("kind"), str):
            out.append(f"extraObjects[{idx}] must be a plain manifest map with string kind, got {obj!r}")
            continue
        if obj["kind"] != "NetworkPolicy":
            continue
        spec = obj.get("spec") or {}
        if "Ingress" in (spec.get("policyTypes") or []) or "ingress" in spec:
            name = (obj.get("metadata") or {}).get("name")
            if name in ingress_policies:
                out.append(f"duplicate Argo CD ingress NetworkPolicy {name!r}")
            ingress_policies[name] = obj

    if set(ingress_policies) != set(EXPECTED_ARGOCD_INGRESS_POLICIES):
        out.append(
            f"Argo CD ingress policy set {sorted(ingress_policies)} != expected {sorted(EXPECTED_ARGOCD_INGRESS_POLICIES)}"
        )
    for name, expected in EXPECTED_ARGOCD_INGRESS_POLICIES.items():
        actual = ingress_policies.get(name)
        if actual != expected:
            out.append(f"Argo CD NetworkPolicy {name} mismatch:\n  got:  {actual!r}\n  want: {expected!r}")
    return out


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
        self.assertEqual(
            binding["roleRef"],
            {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": "observability-alloy"},
        )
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

    def test_least_privilege_rbac_across_all_observability_components(self):
        docs = render_observability()
        objs = by_kind_name(docs)

        self.assertEqual(rbac_findings(docs), [])

        # Exact inventory of rendered RBAC objects so no extra unreviewed role or binding slips in.
        self.assertEqual(
            sorted(d["metadata"]["name"] for d in docs if d["kind"] == "ClusterRole"),
            ["observability-alloy", "observability-kube-state-metrics", "observability-otel-collector"],
        )
        self.assertEqual(
            sorted(d["metadata"]["name"] for d in docs if d["kind"] == "ClusterRoleBinding"),
            ["observability-alloy", "observability-kube-state-metrics", "observability-otel-collector"],
        )
        self.assertEqual(
            sorted((d["metadata"]["namespace"], d["metadata"]["name"]) for d in docs if d["kind"] == "Role"),
            [("default", "observability-otel-collector-apiserver"), ("kube-system", "observability-otel-collector-aws-node")],
        )
        self.assertEqual(
            sorted((d["metadata"]["namespace"], d["metadata"]["name"]) for d in docs if d["kind"] == "RoleBinding"),
            [("default", "observability-otel-collector-apiserver"), ("kube-system", "observability-otel-collector-aws-node")],
        )

        # ServiceAccounts disable default token automount; pods opt in explicitly except Mimir.
        for sa_name in ("alloy", "kube-state-metrics", "otel-collector"):
            self.assertIs(objs[("ServiceAccount", sa_name)]["automountServiceAccountToken"], False)
            pod_spec = objs[("Deployment", sa_name)]["spec"]["template"]["spec"]
            self.assertEqual(pod_spec["serviceAccountName"], sa_name)
            self.assertIs(pod_spec["automountServiceAccountToken"], True)
        self.assertIs(objs[("Deployment", "mimir")]["spec"]["template"]["spec"]["automountServiceAccountToken"], False)

        # kube-state-metrics ClusterRole and binding.
        self.assertEqual(
            objs[("ClusterRole", "observability-kube-state-metrics")]["rules"],
            [{"apiGroups": [""], "resources": ["namespaces", "nodes", "pods"], "verbs": ["get", "list", "watch"]}],
        )
        ksm_crb = objs[("ClusterRoleBinding", "observability-kube-state-metrics")]
        self.assertEqual(
            ksm_crb["roleRef"],
            {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": "observability-kube-state-metrics"},
        )
        self.assertEqual(
            ksm_crb["subjects"],
            [{"kind": "ServiceAccount", "name": "kube-state-metrics", "namespace": "observability"}],
        )

        # otel-collector ClusterRole and binding: nodes, nodes/metrics (never nodes/proxy), /metrics only.
        self.assertEqual(
            objs[("ClusterRole", "observability-otel-collector")]["rules"],
            [
                {"apiGroups": [""], "resources": ["nodes"], "verbs": ["get", "list", "watch"]},
                {"apiGroups": [""], "resources": ["nodes/metrics"], "verbs": ["get"]},
                {"nonResourceURLs": ["/metrics"], "verbs": ["get"]},
            ],
        )
        col_crb = objs[("ClusterRoleBinding", "observability-otel-collector")]
        self.assertEqual(
            col_crb["roleRef"],
            {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": "observability-otel-collector"},
        )
        self.assertEqual(
            col_crb["subjects"],
            [{"kind": "ServiceAccount", "name": "otel-collector", "namespace": "observability"}],
        )

        # Namespaced Roles and RoleBindings confine pod/endpointslice watches strictly to kube-system and default.
        aws_node_role = objs[("Role", "observability-otel-collector-aws-node")]
        self.assertEqual(aws_node_role["metadata"]["namespace"], "kube-system")
        self.assertEqual(aws_node_role["rules"], [{"apiGroups": [""], "resources": ["pods"], "verbs": ["get", "list", "watch"]}])
        aws_node_rb = objs[("RoleBinding", "observability-otel-collector-aws-node")]
        self.assertEqual(aws_node_rb["metadata"]["namespace"], "kube-system")
        self.assertEqual(
            aws_node_rb["roleRef"],
            {"apiGroup": "rbac.authorization.k8s.io", "kind": "Role", "name": "observability-otel-collector-aws-node"},
        )
        self.assertEqual(
            aws_node_rb["subjects"],
            [{"kind": "ServiceAccount", "name": "otel-collector", "namespace": "observability"}],
        )

        apiserver_role = objs[("Role", "observability-otel-collector-apiserver")]
        self.assertEqual(apiserver_role["metadata"]["namespace"], "default")
        self.assertEqual(
            apiserver_role["rules"],
            [
                {"apiGroups": ["discovery.k8s.io"], "resources": ["endpointslices"], "verbs": ["get", "list", "watch"]},
                {"apiGroups": [""], "resources": ["services", "pods"], "verbs": ["get", "list", "watch"]},
            ],
        )
        apiserver_rb = objs[("RoleBinding", "observability-otel-collector-apiserver")]
        self.assertEqual(apiserver_rb["metadata"]["namespace"], "default")
        self.assertEqual(
            apiserver_rb["roleRef"],
            {"apiGroup": "rbac.authorization.k8s.io", "kind": "Role", "name": "observability-otel-collector-apiserver"},
        )
        self.assertEqual(
            apiserver_rb["subjects"],
            [{"kind": "ServiceAccount", "name": "otel-collector", "namespace": "observability"}],
        )

    def test_rbac_findings_rejects_wrong_bindings(self):
        base = render_observability()

        def mutate(kind, name, fn):
            docs = copy.deepcopy(base)
            target = next(d for d in docs if d["kind"] == kind and d["metadata"]["name"] == name)
            fn(target)
            return docs

        planted = {
            "otel-collector bound to cluster-admin": mutate(
                "ClusterRoleBinding", "observability-otel-collector",
                lambda d: d["roleRef"].update(name="cluster-admin"),
            ),
            "kube-state-metrics bound to cluster-admin": mutate(
                "ClusterRoleBinding", "observability-kube-state-metrics",
                lambda d: d["roleRef"].update(name="cluster-admin"),
            ),
            "RoleBinding bound to cluster-admin ClusterRole": mutate(
                "RoleBinding", "observability-otel-collector-aws-node",
                lambda d: d["roleRef"].update(kind="ClusterRole", name="cluster-admin"),
            ),
            "RoleBinding bound to Role in wrong namespace": mutate(
                "RoleBinding", "observability-otel-collector-aws-node",
                lambda d: d["roleRef"].update(name="observability-otel-collector-apiserver"),
            ),
            "RoleBinding with wrong apiGroup": mutate(
                "RoleBinding", "observability-otel-collector-aws-node",
                lambda d: d["roleRef"].update(apiGroup="wrong.group"),
            ),
            "extra ClusterRoleBinding to cluster-admin": copy.deepcopy(base) + [{
                "apiVersion": "rbac.authorization.k8s.io/v1",
                "kind": "ClusterRoleBinding",
                "metadata": {"name": "rogue-admin"},
                "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": "cluster-admin"},
                "subjects": [{"kind": "ServiceAccount", "name": "otel-collector", "namespace": "observability"}],
            }],
            "ClusterRole grants nodes/proxy": mutate(
                "ClusterRole", "observability-otel-collector",
                lambda d: d["rules"].append({"apiGroups": [""], "resources": ["nodes/proxy"], "verbs": ["get"]}),
            ),
            "ClusterRole grants glob wildcard nodes/*": mutate(
                "ClusterRole", "observability-otel-collector",
                lambda d: d["rules"].append({"apiGroups": [""], "resources": ["nodes/*"], "verbs": ["get"]}),
            ),
            "ClusterRole grants nonResourceURLs /*": mutate(
                "ClusterRole", "observability-otel-collector",
                lambda d: d["rules"].append({"nonResourceURLs": ["/*"], "verbs": ["get"]}),
            ),
            "ClusterRole adds aggregationRule": mutate(
                "ClusterRole", "observability-otel-collector",
                lambda d: d.update(aggregationRule={"clusterRoleSelectors": [{}]}),
            ),
        }
        for label, docs in planted.items():
            self.assertTrue(rbac_findings(docs), f"expected RBAC failure for: {label}")

    def test_network_policies_default_and_custom_controller(self):
        docs = render_observability()
        objs = by_kind_name(docs)

        dns_np = objs[("NetworkPolicy", "observability-dns")]
        self.assertIn({"ipBlock": {"cidr": "172.20.0.10/32"}}, dns_np["spec"]["egress"][0]["to"])

        # otel-collector K8s NetworkPolicy opens egress to Mimir (9009), kube-state-metrics (8080), and Argo CD controller (8082).
        col_np = objs[("NetworkPolicy", "collector-backends")]
        self.assertEqual(col_np["spec"]["ingress"], [])
        self.assertEqual(
            col_np["spec"]["egress"],
            [
                {"to": [{"podSelector": {"matchLabels": {"app.kubernetes.io/name": "mimir"}}}], "ports": [{"protocol": "TCP", "port": 9009}]},
                {"to": [{"podSelector": {"matchLabels": {"app.kubernetes.io/name": "kube-state-metrics"}}}], "ports": [{"protocol": "TCP", "port": 8080}]},
                {
                    "to": [{
                        "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "argocd"}},
                        "podSelector": {"matchLabels": {"app.kubernetes.io/name": "argocd-application-controller"}},
                    }],
                    "ports": [{"protocol": "TCP", "port": 8082}],
                },
            ],
        )

        # otel-collector CiliumNetworkPolicy opens kube-apiserver:443 and host/remote-node:10250,61678.
        col_cnp = objs[("CiliumNetworkPolicy", "otel-collector-host-egress")]
        self.assertEqual(col_cnp["spec"]["endpointSelector"], {"matchLabels": {"app.kubernetes.io/name": "otel-collector"}})
        self.assertEqual(
            col_cnp["spec"]["egress"],
            [
                {"toEntities": ["kube-apiserver"], "toPorts": [{"ports": [{"port": "443", "protocol": "TCP"}]}]},
                {
                    "toEntities": ["host", "remote-node"],
                    "toPorts": [{"ports": [{"port": "10250", "protocol": "TCP"}, {"port": "61678", "protocol": "TCP"}]}],
                },
            ],
        )

        # kube-state-metrics admits only otel-collector on TCP 8080 and reaches kube-apiserver via Cilium entity.
        ksm_np = objs[("NetworkPolicy", "kube-state-metrics")]
        self.assertEqual(ksm_np["spec"]["policyTypes"], ["Ingress"])
        self.assertEqual(
            ksm_np["spec"]["ingress"],
            [{"from": [{"podSelector": {"matchLabels": {"app.kubernetes.io/name": "otel-collector"}}}], "ports": [{"protocol": "TCP", "port": 8080}]}],
        )
        ksm_cnp = objs[("CiliumNetworkPolicy", "kube-state-metrics-api")]
        self.assertEqual(ksm_cnp["spec"]["endpointSelector"], {"matchLabels": {"app.kubernetes.io/name": "kube-state-metrics"}})
        self.assertEqual(
            ksm_cnp["spec"]["egress"],
            [{"toEntities": ["kube-apiserver"], "toPorts": [{"ports": [{"port": "443", "protocol": "TCP"}]}]}],
        )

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

        # Verify host-chart observability policies: Mimir ingress from otel-node and otel-node CiliumNetworkPolicy egress.
        host_raw = run_helm("template", "host", "--namespace", "argocd", str(HOST_CHART), "-f", str(MANIFEST), "-f", str(HOST_VALUES)).stdout
        host_obs_policies = [
            d
            for chunk in re.split(r"(?m)^---\s*$", host_raw)
            if ("kind: NetworkPolicy" in chunk or "kind: CiliumNetworkPolicy" in chunk) and "namespace: observability" in chunk
            for d in [yaml.safe_load(chunk)]
            if isinstance(d, dict)
            and d.get("kind") in ("NetworkPolicy", "CiliumNetworkPolicy")
            and (d.get("metadata") or {}).get("namespace") == "observability"
        ]
        host_obs_by_key = {(d["kind"], d["metadata"]["name"]): d for d in host_obs_policies}

        host_mimir_ingress = [
            d for d in host_obs_policies
            if d["kind"] == "NetworkPolicy"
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

        # otel-node K8s NetworkPolicy opens only Mimir TCP 9009; local kubelet :10250 and API :443 use CiliumNetworkPolicy.
        otel_node_np = host_obs_by_key[("NetworkPolicy", "otel-node")]
        self.assertEqual(otel_node_np["spec"]["podSelector"], {"matchLabels": {"app.kubernetes.io/name": "otel-node"}})
        self.assertEqual(otel_node_np["spec"]["policyTypes"], ["Egress"])
        self.assertEqual(
            otel_node_np["spec"]["egress"],
            [{"to": [{"podSelector": {"matchLabels": {"app.kubernetes.io/name": "mimir"}}}], "ports": [{"protocol": "TCP", "port": 9009}]}],
        )
        otel_node_cnp = host_obs_by_key[("CiliumNetworkPolicy", "otel-node-host-egress")]
        self.assertEqual(otel_node_cnp["spec"]["endpointSelector"], {"matchLabels": {"app.kubernetes.io/name": "otel-node"}})
        self.assertEqual(
            otel_node_cnp["spec"]["egress"],
            [
                {"toEntities": ["host"], "toPorts": [{"ports": [{"port": "10250", "protocol": "TCP"}]}]},
                {"toEntities": ["kube-apiserver"], "toPorts": [{"ports": [{"port": "443", "protocol": "TCP"}]}]},
            ],
        )

        alloy_np = objs[("NetworkPolicy", "alloy-ruler")]
        self.assertEqual(alloy_np["spec"]["policyTypes"], ["Egress"])
        self.assertEqual(
            alloy_np["spec"]["egress"],
            [{"to": [{"podSelector": {"matchLabels": {"app.kubernetes.io/name": "mimir"}}}], "ports": [{"protocol": "TCP", "port": 9009}]}],
        )

        alloy_cnp = objs[("CiliumNetworkPolicy", "alloy-api")]
        self.assertEqual(alloy_cnp["spec"]["endpointSelector"], {"matchLabels": {"app.kubernetes.io/name": "alloy"}})
        self.assertEqual(
            alloy_cnp["spec"]["egress"],
            [{"toEntities": ["kube-apiserver"], "toPorts": [{"ports": [{"port": "443", "protocol": "TCP"}]}]}],
        )

        # Fallback default controllerNamespace when omitted from valuesObject.
        default_objs = by_kind_name(render_observability(remove_keys=("controllerNamespace",)))
        default_peers = default_objs[("NetworkPolicy", "mimir-clients")]["spec"]["ingress"][0]["from"]
        self.assertIn({"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "workspace-controller"}}}, default_peers)

        custom_objs = by_kind_name(render_observability({"controllerNamespace": "custom-ctrl"}))
        custom_peers = custom_objs[("NetworkPolicy", "mimir-clients")]["spec"]["ingress"][0]["from"]
        self.assertIn({"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "custom-ctrl"}}}, custom_peers)

    def test_argocd_controller_metrics_enabled_with_strict_ingress(self):
        tf_text = CELL_ADDONS_MAIN.read_text(encoding="utf-8")
        values = decode_argocd_helm_values(tf_text)
        self.assertNotIn("networkPolicy", values["global"])
        self.assertEqual(argocd_ingress_findings(values), [])

    def test_argocd_ingress_rejects_wrong_access(self):
        tf_text = CELL_ADDONS_MAIN.read_text(encoding="utf-8")
        # 1. Splitting namespaceSelector and podSelector into two separate `from` items opens 8082 to all observability pods.
        split_from = tf_text.replace(
            '            namespaceSelector = { matchLabels = { "kubernetes.io/metadata.name" = "observability" } }\n'
            '            podSelector       = { matchLabels = { "app.kubernetes.io/name" = "otel-collector" } }',
            '            namespaceSelector = { matchLabels = { "kubernetes.io/metadata.name" = "observability" } }\n'
            '          }, {\n'
            '            podSelector       = { matchLabels = { "app.kubernetes.io/name" = "otel-collector" } }',
        )
        self.assertNotEqual(split_from, tf_text)
        self.assertTrue(argocd_ingress_findings(decode_argocd_helm_values(split_from)))

        # 2. Moving port 8082 onto another policy and changing controller port fails.
        wrong_port = tf_text.replace(
            'ports = [{ protocol = "TCP", port = 8082 }]',
            'ports = [{ protocol = "TCP", port = 8080 }]',
        ).replace(
            'ports = [{ protocol = "TCP", port = 8081 }]',
            'ports = [{ protocol = "TCP", port = 8081 }, { protocol = "TCP", port = 8082 }]',
        )
        self.assertNotEqual(wrong_port, tf_text)
        self.assertTrue(argocd_ingress_findings(decode_argocd_helm_values(wrong_port)))

        # 3. Enabling the chart's broad global.networkPolicy fails.
        chart_np = tf_text.replace(
            'env = [{ name = "DISABLE_HTTP2", value = "true" }]',
            'env = [{ name = "DISABLE_HTTP2", value = "true" }]\n      networkPolicy = { create = true }',
        )
        self.assertNotEqual(chart_np, tf_text)
        self.assertTrue(argocd_ingress_findings(decode_argocd_helm_values(chart_np)))

        # 4. Adding a second ingress NetworkPolicy opening port 8082 fails.
        extra_np = tf_text.replace(
            '      metadata   = { name = "argocd-redis-ingress", namespace = "argocd" }',
            '      metadata   = { name = "argocd-extra-ingress", namespace = "argocd" }\n'
            '      spec = { podSelector = {}, policyTypes = ["Ingress"], ingress = [{ ports = [{ protocol = "TCP", port = 8082 }] }] }\n'
            '      }, {\n'
            '      apiVersion = "networking.k8s.io/v1"\n'
            '      kind       = "NetworkPolicy"\n'
            '      metadata   = { name = "argocd-redis-ingress", namespace = "argocd" }',
        )
        self.assertNotEqual(extra_np, tf_text)
        self.assertTrue(argocd_ingress_findings(decode_argocd_helm_values(extra_np)))

        # 5. Wrapping an extraObjects entry in merge(...) fails closed instead of being skipped.
        wrapped_np = tf_text.replace(
            '    }]\n  })]',
            '    }, merge({ apiVersion = "networking.k8s.io/v1", kind = "NetworkPolicy", metadata = { name = "rogue", namespace = "argocd" } }, {})]\n  })]',
        )
        self.assertNotEqual(wrapped_np, tf_text)
        self.assertTrue(argocd_ingress_findings(decode_argocd_helm_values(wrapped_np)))

        # 6. Unrelated HCL later in main.tf (e.g. arithmetic) never breaks decoding of local.values.
        self.assertEqual(argocd_ingress_findings(decode_argocd_helm_values(tf_text + "\nlocals { unrelated = 1 + 2 }\n")), [])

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
        # kube-state-metrics label allowlist uses suedwind's labelPrefix, never nordwind.
        ksm_args = objs[("Deployment", "kube-state-metrics")]["spec"]["template"]["spec"]["containers"][0]["args"]
        self.assertTrue(any("ws.suedwind.example.org/stream" in a for a in ksm_args))
        self.assertTrue(any("ws.suedwind.example.org/pool" in a for a in ksm_args))
        self.assertTrue(any("ws.suedwind.example.org/task" in a for a in ksm_args))

    def test_enable_runtime_false_and_negative_gates(self):
        docs = render_observability(
            overrides={"enableRuntime": False},
            remove_keys=("serviceCidr", "vpcCidr", "kubeDns"),
        )
        self.assertEqual([d["spec"]["replicas"] for d in docs if d["kind"] == "Deployment"], [0, 0, 0, 0])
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
            ({"labelPrefix": "not-a-dns-name"}, (), "observability"),
            ({"labelPrefix": "bad.example.org,pods=[*]"}, (), "observability"),
            ({"labelPrefix": "a" * 50 + ".example.org"}, (), "observability"),
            ({}, ("labelPrefix",), "observability"),
            ({"kubernetesApi": "172.20.0.1"}, (), "observability"),
            ({"serviceCidr": "not-a-cidr"}, (), "observability"),
            ({}, ("vpcCidr",), "observability"),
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
        self.assertEqual(deployments, ["alloy", "kube-state-metrics", "mimir", "otel-collector"])
        self.assertEqual(services, ["kube-state-metrics", "mimir", "otel-collector"])
        self.assertEqual(certs, ["mimir-tls", "observability-ca", "otel-collector-tls"])

        forbidden = re.compile(r"\b(loki|tempo|dashboard)\b|grafana(?!/mimir|/alloy)", re.IGNORECASE)
        for doc in docs:
            text = yaml.safe_dump(doc)
            match = forbidden.search(text)
            if match is not None:
                self.fail(f"removed component reference {match.group(0)!r} in {doc['kind']}/{doc['metadata']['name']}")

    def test_upstream_pins_match_catalog_and_deployments(self):
        pins = json.loads(UPSTREAM.read_text(encoding="utf-8"))
        self.assertEqual(set(pins["components"].keys()), {"alloy", "collector", "kube-state-metrics", "mimir"})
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
        for comp, deploy_name in (
            ("alloy", "alloy"),
            ("collector", "otel-collector"),
            ("kube-state-metrics", "kube-state-metrics"),
            ("mimir", "mimir"),
        ):
            meta = pins["components"][comp]
            expected_image = f"{values['registry']}/{meta['ecr_repository']}@{meta['arm64_digest']}"
            actual_image = objs[("Deployment", deploy_name)]["spec"]["template"]["spec"]["containers"][0]["image"]
            self.assertEqual(actual_image, expected_image)

    def test_core_enabled_k8sattributes_rbac_and_network_isolation(self):
        # Standalone default omits core collector port 4320, k8sattributes, and cluster-wide pods/namespaces watch.
        standalone = by_kind_name(render_observability())
        standalone_role = standalone[("ClusterRole", "observability-otel-collector")]
        self.assertFalse(
            any("pods" in r.get("resources", []) or "namespaces" in r.get("resources", []) for r in standalone_role["rules"])
        )
        standalone_cfg = yaml.safe_load(standalone[("ConfigMap", "otel-collector-config")]["data"]["collector.yaml"])
        self.assertNotIn("otlp/core", standalone_cfg["receivers"])
        self.assertNotIn("k8sattributes/stream", standalone_cfg["processors"])
        self.assertNotIn("prometheus_remote_write/mimir_core", standalone_cfg["exporters"])

        # Core-enabled opens port 4320 with pod-IP-only k8sattributes Stream enrichment, anti-spoofing, and label promotion.
        docs = render_observability({"coreEnabled": True})
        objs = by_kind_name(docs)
        cfg = yaml.safe_load(objs[("ConfigMap", "otel-collector-config")]["data"]["collector.yaml"])
        self.assertEqual(cfg["receivers"]["otlp/core"]["protocols"]["http"]["endpoint"], "0.0.0.0:4320")
        k8s_attr = cfg["processors"]["k8sattributes/stream"]
        self.assertEqual(k8s_attr["pod_association"], [{"sources": [{"from": "connection"}]}])
        self.assertEqual(k8s_attr["extract"]["labels"], [{"tag_name": "stream", "key": "ws.nordwind.example.org/stream", "from": "namespace"}])
        self.assertEqual(
            cfg["service"]["pipelines"]["metrics/core"],
            {
                "receivers": ["otlp/core"],
                "processors": [
                    "memory_limiter",
                    "transform/strip-client-stream",
                    "k8sattributes/stream",
                    "resource/core",
                    "transform/bound-core-attrs",
                ],
                "exporters": ["prometheus_remote_write/mimir_core"],
            },
        )
        strip_blocks = {
            b["context"]: b["statements"]
            for b in cfg["processors"]["transform/strip-client-stream"]["metric_statements"]
        }
        self.assertEqual(set(strip_blocks.keys()), {"resource", "datapoint"})
        for attr in ("stream", "factory", "cell", "k8s.namespace.name"):
            self.assertIn(f'delete_key(attributes, "{attr}")', strip_blocks["resource"])
            self.assertIn(f'delete_key(attributes, "{attr}")', strip_blocks["datapoint"])
        self.assertIn(
            'delete_matching_keys(attributes, "^k8s[^A-Za-z0-9]namespace[^A-Za-z0-9]name$")',
            strip_blocks["datapoint"],
        )
        self.assertEqual(
            cfg["processors"]["transform/bound-core-attrs"]["metric_statements"],
            [{
                "context": "resource",
                "statements": ['keep_keys(attributes, ["factory", "cell", "stream", "k8s.namespace.name"])'],
            }],
        )
        mimir_core = cfg["exporters"]["prometheus_remote_write/mimir_core"]
        self.assertIs(mimir_core["resource_to_telemetry_conversion"]["enabled"], True)
        self.assertIs(mimir_core["target_info"]["enabled"], False)

        role = objs[("ClusterRole", "observability-otel-collector")]
        self.assertIn({"apiGroups": [""], "resources": ["pods", "namespaces"], "verbs": ["get", "list", "watch"]}, role["rules"])
        pod_spec = objs[("Deployment", "otel-collector")]["spec"]["template"]["spec"]
        self.assertEqual(pod_spec["serviceAccountName"], "otel-collector")
        self.assertIs(pod_spec["automountServiceAccountToken"], True)
        svc_ports = {p["name"]: p["port"] for p in objs[("Service", "otel-collector")]["spec"]["ports"]}
        self.assertEqual(svc_ports, {"https": 4318, "otlp-core": 4320})

        collector_np = objs[("NetworkPolicy", "collector-backends")]["spec"]
        self.assertEqual(collector_np["ingress"][0]["ports"], [{"protocol": "TCP", "port": 4320}])
        self.assertEqual(len(collector_np["ingress"][0]["from"]), 3)
        self.assertIn(
            {
                "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "core"}},
                "podSelector": {"matchLabels": {"app.kubernetes.io/name": "nexus-kernel", "app.kubernetes.io/component": "node"}},
            },
            collector_np["ingress"][0]["from"],
        )

        # Mimir port 9009 remains strictly isolated (no Stream workloads, no core namespace).
        mimir_from = objs[("NetworkPolicy", "mimir-clients")]["spec"]["ingress"][0]["from"]
        self.assertEqual(len(mimir_from), 3)

        # Standalone and coreEnabled-without-costBucket omit port 4321 and awss3/model_usage.
        self.assertNotIn("otlp/gateway_logs", cfg["receivers"])
        self.assertNotIn("awss3/model_usage", cfg["exporters"])
        self.assertNotIn("logs/model_usage", cfg["service"]["pipelines"])
        core_cnp = objs[("CiliumNetworkPolicy", "otel-collector-host-egress")]["spec"]["egress"]
        self.assertFalse(any("toCIDRSet" in r for r in core_cnp))

    def test_model_usage_gateway_logs_pipeline_and_isolation(self):
        """Issue #106: dedicated gateway-only OTLP/HTTP port 4321 -> k8sattributes peer check -> JSON-lines body -> awss3."""
        docs = render_observability({
            "coreEnabled": True,
            "costBucket": "nordwind-999988887777-kosten",
            "costRegion": "eu-central-1",
            "hostedModelProvider": "hosted-example",
            "selfHostedModelProvider": "vllm-example",
        })
        objs = by_kind_name(docs)
        self.assertEqual(rbac_findings(docs), [])

        svc_ports = {p["name"]: p["port"] for p in objs[("Service", "otel-collector")]["spec"]["ports"]}
        self.assertEqual(svc_ports, {"https": 4318, "otlp-core": 4320, "otlp-gw-logs": 4321})

        # Port 4321 admits STRICTLY core-gateway/{model-gateway,model-gateway-internal} (never Stream pods, which share port 4320).
        collector_np = objs[("NetworkPolicy", "collector-backends")]["spec"]
        port_4321_rules = [r for r in collector_np["ingress"] if r["ports"] == [{"protocol": "TCP", "port": 4321}]]
        self.assertEqual(len(port_4321_rules), 1)
        self.assertEqual(
            port_4321_rules[0]["from"],
            [
                {
                    "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "core-gateway"}},
                    "podSelector": {"matchLabels": {"gateway.networking.k8s.io/gateway-name": "model-gateway"}},
                },
                {
                    "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "core-gateway"}},
                    "podSelector": {"matchLabels": {"gateway.networking.k8s.io/gateway-name": "model-gateway-internal"}},
                },
            ],
        )

        # CiliumNetworkPolicy opens EKS Pod Identity (host:80) and HTTPS S3 outside link-local/VPC/Service CIDRs.
        s3_cnp = objs[("CiliumNetworkPolicy", "otel-collector-host-egress")]["spec"]
        self.assertEqual(s3_cnp["endpointSelector"], {"matchLabels": {"app.kubernetes.io/name": "otel-collector"}})
        self.assertIn({"toEntities": ["host"], "toPorts": [{"ports": [{"port": "80", "protocol": "TCP"}]}]}, s3_cnp["egress"])
        self.assertTrue(any(
            "toCIDRSet" in r and r["toPorts"] == [{"ports": [{"port": "443", "protocol": "TCP"}]}]
            for r in s3_cnp["egress"]
        ))

        cfg = yaml.safe_load(objs[("ConfigMap", "otel-collector-config")]["data"]["collector.yaml"])
        self.assertEqual(cfg["receivers"]["otlp/gateway_logs"]["protocols"]["http"]["endpoint"], "0.0.0.0:4321")
        self.assertEqual(
            cfg["service"]["pipelines"]["logs/model_usage"],
            {
                "receivers": ["otlp/gateway_logs"],
                "processors": [
                    "memory_limiter",
                    "transform/strip-model-usage-peer",
                    "k8sattributes/model_usage",
                    "filter/model_usage",
                    "transform/model_usage",
                    "batch/model_usage",
                ],
                "exporters": ["awss3/model_usage"],
            },
        )
        s3_exp = cfg["exporters"]["awss3/model_usage"]
        self.assertEqual(s3_exp["marshaler"], "body")
        self.assertEqual(s3_exp["s3uploader"]["s3_bucket"], "nordwind-999988887777-kosten")
        self.assertEqual(s3_exp["s3uploader"]["region"], "eu-central-1")
        self.assertEqual(s3_exp["s3uploader"]["s3_prefix"], "model-usage")
        self.assertEqual(s3_exp["s3uploader"]["s3_partition_format"], "BILLING_PERIOD=%Y-%m")
        self.assertEqual(s3_exp["s3uploader"]["s3_partition_timezone"], "UTC")
        self.assertEqual(s3_exp["s3uploader"]["file_prefix"], "gw-")
        self.assertEqual(s3_exp["s3uploader"]["compression"], "gzip")
        self.assertEqual(cfg["processors"]["batch/model_usage"]["send_batch_max_size"], 200)
        filter_conds = cfg["processors"]["filter/model_usage"]["logs"]["log_record"]
        self.assertIn(
            'resource.attributes["gateway.name"] != "model-gateway" and resource.attributes["gateway.name"] != "model-gateway-internal"',
            filter_conds,
        )
        log_stmts = cfg["processors"]["transform/model_usage"]["log_statements"][0]["statements"]
        self.assertIn('set(body["gateway"], resource.attributes["gateway.name"])', log_stmts)
        self.assertIn(
            'set(body["provider"], "hosted-example") where resource.attributes["gateway.name"] == "model-gateway-internal" and attributes["provider"] == "hosted"',
            log_stmts,
        )
        self.assertIn(
            'set(body["provider"], "vllm-example") where resource.attributes["gateway.name"] == "model-gateway-internal" and attributes["provider"] == "self-hosted"',
            log_stmts,
        )
        self.assertIn('set(body["invocation_id"], UUID())', log_stmts)
        self.assertIn(
            'set(body["task"], attributes["task"]) where IsString(attributes["task"]) and IsMatch(attributes["task"], "^[A-Za-z0-9._:/#-]{1,128}$")',
            log_stmts,
        )
        self.assertIn(
            'set(body["epic"], attributes["epic"]) where IsString(attributes["epic"]) and IsMatch(attributes["epic"], "^[A-Za-z0-9._:/#-]{1,128}$")',
            log_stmts,
        )
        self.assertIn(
            'set(body["data_class"], attributes["data_class"]) where IsString(attributes["data_class"]) and IsMatch(attributes["data_class"], "^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")',
            log_stmts,
        )
        self.assertIn('delete_key(attributes, "task") where body["task"] == nil', log_stmts)
        self.assertIn('delete_key(attributes, "epic") where body["epic"] == nil', log_stmts)
        self.assertIn('delete_key(attributes, "data_class") where body["data_class"] == nil', log_stmts)
        keep_stmt = next(s for s in log_stmts if s.startswith("keep_keys(attributes,"))
        for attr in ("task", "epic", "data_class"):
            self.assertIn(f'"{attr}"', keep_stmt)
        self.assertFalse(any("trace_id" in s for s in log_stmts))
        # Negative gates: costBucket without costRegion and malformed model provider slugs fail render.
        bad = try_render_observability({"coreEnabled": True, "costBucket": "nordwind-999988887777-kosten", "costRegion": ""})
        self.assertNotEqual(bad.returncode, 0)
        bad_prov = try_render_observability({
            "coreEnabled": True,
            "costBucket": "nordwind-999988887777-kosten",
            "costRegion": "eu-central-1",
            "hostedModelProvider": 'bad"quote',
        })
        self.assertNotEqual(bad_prov.returncode, 0)


if __name__ == "__main__":
    unittest.main()
