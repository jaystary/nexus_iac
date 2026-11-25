#!/usr/bin/env python3
"""Validate every rendered OpenTelemetry Collector config with the pinned otelcol-contrib binary.

Usage: otelcol_validate.py FILE...

Discovers every Deployment, DaemonSet, or StatefulSet running otel/opentelemetry-collector-contrib in each given
rendered manifest file (requiring at least one collector config per file), resolves its --config=<path> mount
back to its ConfigMap key, checks that every referenced environment variable is declared by the workload, and
runs `otelcol-contrib validate` against the pinned toolchain binary (whose version is held in lockstep with
infra/spiegel/images.txt by fetch_test.py).

Validation always runs deterministically offline against temporary stub fixtures for the in-cluster
ServiceAccount mount (/var/run/secrets/kubernetes.io/serviceaccount/), never reading a live pod token:
- For Prometheus scrape_configs authorization.credentials_file, the exact verified ServiceAccount token path
  is redirected to a temporary token file without re-serializing YAML.
- For kubeletstats and k8sattributes (whose serviceAccount clients hardcode the mount path in Go), the raw
  config is verified to declare serviceAccount auth and passed unmodified to `otelcol-contrib validate` with
  minimal --set overrides pointing at a temporary stub CA certificate and kubeconfig.
"""
from dataclasses import dataclass
import json
import os
import pathlib
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
SA_DIR = "/var/run/secrets/kubernetes.io/serviceaccount"
SA_TOKEN = f"{SA_DIR}/token"
SA_CA = f"{SA_DIR}/ca.crt"
WORKLOAD_KINDS = {"Deployment", "DaemonSet", "StatefulSet"}
COLLECTOR_IMAGE = re.compile(r"(?:^|/)otel/opentelemetry-collector-contrib(?::[^@\s]+)?(?:@sha256:[0-9a-f]{64})?$")
ENV_REF = re.compile(r"\$\{env:([A-Za-z_][A-Za-z0-9_]*)(?:[^}]*)\}")
CRED_FILE_LINE = re.compile(
    r"(\bcredentials_file\s*:\s*)(?:[\"'])?/var/run/secrets/kubernetes\.io/serviceaccount/token(?:[\"'])?(?=[\s,}\n]|$)"
)

# Throwaway self-signed public EC P-256 certificate (CN=offline-validate-stub, private key discarded at creation)
# so Go's x509.ParseCertificate accepts the stub CA file without needing an external openssl binary on PATH.
STUB_CA_PEM = (
    "-----BEGIN CERTIFICATE-----\n"
    "MIIBlzCCAT2gAwIBAgIUFRtg+9zF126zy7OW3wDTSH6groAwCgYIKoZIzj0EAwIw\n"
    "IDEeMBwGA1UEAwwVb2ZmbGluZS12YWxpZGF0ZS1zdHViMCAXDTI2MTEyNTAyNTMy\n"
    "N1oYDzIxMjYxMTAxMDI1MzI3WjAgMR4wHAYDVQQDDBVvZmZsaW5lLXZhbGlkYXRl\n"
    "LXN0dWIwWTATBgcqhkjOPQIBBggqhkjOPQMBBwNCAAT2yOx3w6vJYBDqByWZjzsT\n"
    "J4H8YOLqio5GdXhKHOCnwU5udj53eAFCCKMJ+v8y+9KsFq7zX9gltPypHh+W+Kl5\n"
    "o1MwUTAdBgNVHQ4EFgQUdVt1V4a/lWejFS5BAzlavB8edcowHwYDVR0jBBgwFoAU\n"
    "dVt1V4a/lWejFS5BAzlavB8edcowDwYDVR0TAQH/BAUwAwEB/zAKBggqhkjOPQQD\n"
    "AgNIADBFAiBvY0Ccstn5vuQ12s//x10bACQvONkZsLHFnGrGZ+oAvQIhAJXmsdlw\n"
    "UjENGd/dkfnjZJcYyAQMeIJN1vH2j9bkzmzL\n"
    "-----END CERTIFICATE-----\n"
)

STUB_ENV_DEFAULTS = {
    "K8S_NODE_IP": "127.0.0.1",
    "K8S_NODE_NAME": "node-1",
}


@dataclass(frozen=True)
class CollectorConfig:
    source: str
    kind: str
    namespace: str
    workload: str
    configmap: str
    key: str
    text: str
    env_names: frozenset


@dataclass(frozen=True)
class StubFixtures:
    token: pathlib.Path
    ca_crt: pathlib.Path
    kubeconfig: pathlib.Path


def otelcol_binary():
    """Return the pinned otelcol-contrib binary path after checking its version matches tools/toolchain/versions.json."""
    binary = None
    out = subprocess.check_output(
        [sys.executable, str(ROOT / "tools/toolchain/fetch.py"), "--dir"],
        text=True,
    ).strip()
    candidate = pathlib.Path(out) / "bin" / "otelcol-contrib"
    if candidate.is_file():
        binary = str(candidate)
    if not binary:
        binary = shutil.which("otelcol-contrib")
    if not binary:
        raise RuntimeError("required toolchain binary otelcol-contrib not found; run make toolchain")

    versions = json.loads((ROOT / "tools/toolchain/versions.json").read_text(encoding="utf-8"))["tools"]
    pinned = next(t["version"] for t in versions if t["name"] == "otelcol-contrib")
    res = subprocess.run([binary, "--version"], capture_output=True, text=True, check=False)
    version_out = (res.stdout + res.stderr).strip()
    if res.returncode != 0 or not re.search(rf"\bversion\s+v?{re.escape(pinned)}(?:\s|$)", version_out):
        raise RuntimeError(f"otelcol-contrib at {binary} reported {version_out!r}, expected version {pinned}")
    return binary


def make_fixtures(directory):
    token = directory / "token"
    token.write_text("offline-validate-token\n", encoding="utf-8")
    ca_crt = directory / "ca.crt"
    ca_crt.write_text(STUB_CA_PEM, encoding="utf-8")
    kubeconfig = directory / "kubeconfig"
    kubeconfig.write_text(
        "apiVersion: v1\n"
        "kind: Config\n"
        "clusters:\n"
        "- name: stub\n"
        "  cluster:\n"
        "    server: https://127.0.0.1:6443\n"
        f"    certificate-authority: {json.dumps(str(ca_crt))}\n"
        "contexts:\n"
        "- name: stub\n"
        "  context:\n"
        "    cluster: stub\n"
        "    user: stub\n"
        "current-context: stub\n"
        "users:\n"
        "- name: stub\n"
        "  user:\n"
        "    token: offline-validate-token\n",
        encoding="utf-8",
    )
    return StubFixtures(token=token, ca_crt=ca_crt, kubeconfig=kubeconfig)


def _config_args(args):
    out = []
    i = 0
    while i < len(args):
        arg = str(args[i])
        if arg.startswith("--config="):
            out.append(arg[len("--config="):])
        elif arg == "--config" and i + 1 < len(args):
            out.append(str(args[i + 1]))
            i += 1
        i += 1
    return out


def discover_configs(docs, source):
    """Discover every collector ConfigMap entry referenced by a workload running otelcol-contrib in docs."""
    configmaps = {
        ((d.get("metadata") or {}).get("namespace", ""), (d.get("metadata") or {}).get("name", "")): d
        for d in docs
        if isinstance(d, dict) and d.get("kind") == "ConfigMap"
    }
    found = []
    errors = []
    for doc in docs:
        if not isinstance(doc, dict) or doc.get("kind") not in WORKLOAD_KINDS:
            continue
        meta = doc.get("metadata") or {}
        ns = meta.get("namespace", "")
        name = meta.get("name", "")
        pod = ((doc.get("spec") or {}).get("template") or {}).get("spec") or {}
        volumes = {v["name"]: v for v in (pod.get("volumes") or []) if isinstance(v, dict) and v.get("name")}
        for container in (pod.get("containers") or []) + (pod.get("initContainers") or []):
            image = str(container.get("image") or "")
            if not COLLECTOR_IMAGE.search(image):
                continue
            where = f"{source}: {doc['kind']} {ns}/{name} container {container.get('name')}"
            argv = list(container.get("command") or []) + list(container.get("args") or [])
            cfg_paths = _config_args(argv)
            if not cfg_paths:
                errors.append(f"{where}: collector container has no --config argument")
                continue
            env_names = frozenset(
                e["name"] for e in (container.get("env") or []) if isinstance(e, dict) and e.get("name")
            )
            mounts = sorted(
                (m for m in (container.get("volumeMounts") or []) if isinstance(m, dict) and m.get("mountPath")),
                key=lambda m: len(posixpath.normpath(m["mountPath"])),
                reverse=True,
            )
            for raw_path in cfg_paths:
                cfg_path = raw_path[len("file:"):] if raw_path.startswith("file:") else raw_path
                norm_path = posixpath.normpath(cfg_path)
                mount = next(
                    (
                        m
                        for m in mounts
                        if norm_path == posixpath.normpath(m["mountPath"])
                        or norm_path.startswith(posixpath.normpath(m["mountPath"]).rstrip("/") + "/")
                    ),
                    None,
                )
                if mount is None:
                    errors.append(f"{where}: --config={raw_path} matches no volumeMount")
                    continue
                vol = volumes.get(mount.get("name"))
                cm_vol = (vol or {}).get("configMap")
                if not isinstance(cm_vol, dict) or not cm_vol.get("name"):
                    errors.append(f"{where}: volume {mount.get('name')!r} for {raw_path} is not a ConfigMap volume")
                    continue
                cm_name = cm_vol["name"]
                cm_doc = configmaps.get((ns, cm_name))
                if cm_doc is None:
                    errors.append(f"{where}: ConfigMap {ns}/{cm_name} not found in {source}")
                    continue
                mount_path = posixpath.normpath(mount["mountPath"])
                if norm_path == mount_path:
                    sub_path = mount.get("subPath")
                    if not isinstance(sub_path, str) or not sub_path:
                        errors.append(f"{where}: --config={raw_path} equals mountPath without subPath")
                        continue
                    rel = posixpath.normpath(sub_path)
                else:
                    rel = posixpath.relpath(norm_path, mount_path)
                items = cm_vol.get("items")
                if isinstance(items, list) and items:
                    key = next((it["key"] for it in items if isinstance(it, dict) and it.get("path") == rel), None)
                    if key is None:
                        errors.append(f"{where}: path {rel!r} is not projected by configMap.items on {ns}/{cm_name}")
                        continue
                else:
                    key = rel
                data = cm_doc.get("data") or {}
                if key not in data or not isinstance(data[key], str):
                    errors.append(f"{where}: string key {key!r} missing from ConfigMap {ns}/{cm_name}")
                    continue
                found.append(
                    CollectorConfig(
                        source=source,
                        kind=doc["kind"],
                        namespace=ns,
                        workload=name,
                        configmap=cm_name,
                        key=key,
                        text=data[key],
                        env_names=env_names,
                    )
                )
    return found, errors


def validate_config(cfg, binary, fixtures):
    """Validate one CollectorConfig with the real otelcol-contrib binary. Returns a list of error strings."""
    label = f"{cfg.source} {cfg.kind} {cfg.namespace}/{cfg.workload} ({cfg.configmap}/{cfg.key})"
    if not isinstance(cfg.text, str):
        return [f"{label}: collector config must be a string"]
    try:
        parsed = yaml.safe_load(cfg.text)
    except yaml.YAMLError as err:
        return [f"{label}: YAML parse error: {err}"]
    if not isinstance(parsed, dict):
        return [f"{label}: collector config must be a YAML mapping"]

    errors = []
    referenced_env = set(ENV_REF.findall(cfg.text))
    processors = parsed.get("processors") if isinstance(parsed.get("processors"), dict) else {}
    receivers = parsed.get("receivers") if isinstance(parsed.get("receivers"), dict) else {}

    for pname, pcfg in processors.items():
        if (pname == "k8sattributes" or pname.startswith("k8sattributes/")) and isinstance(pcfg, dict):
            flt = pcfg.get("filter")
            if isinstance(flt, dict) and flt.get("node_from_env_var"):
                referenced_env.add(str(flt["node_from_env_var"]))

    missing_env = sorted(referenced_env - set(cfg.env_names))
    if missing_env:
        errors.append(f"{label}: config references env var(s) not declared on workload: {', '.join(missing_env)}")

    set_flags = []
    env = dict(os.environ)
    for var in sorted(cfg.env_names):
        env[var] = STUB_ENV_DEFAULTS.get(var, "offline-validate-stub")

    # Verify Prometheus in-cluster ServiceAccount token paths before redirecting them offline.
    prom_sa_token_count = 0
    for rname, rcfg in receivers.items():
        if (rname == "prometheus" or rname.startswith("prometheus/")) and isinstance(rcfg, dict):
            prom_cfg = rcfg.get("config")
            scrape_configs = prom_cfg.get("scrape_configs") if isinstance(prom_cfg, dict) else None
            if not isinstance(scrape_configs, list):
                continue
            for job in scrape_configs:
                if not isinstance(job, dict):
                    continue
                auth = job.get("authorization")
                cred = auth.get("credentials_file") if isinstance(auth, dict) else None
                if isinstance(cred, str) and cred.startswith(SA_DIR + "/"):
                    if cred != SA_TOKEN:
                        errors.append(f"{label}: scrape job {job.get('job_name')!r} uses unexpected ServiceAccount path {cred!r}")
                    else:
                        prom_sa_token_count += 1

    # Verify kubeletstats and k8sattributes in-cluster auth before applying minimal --set overrides offline.
    for rname, rcfg in receivers.items():
        if (rname == "kubeletstats" or rname.startswith("kubeletstats/")) and isinstance(rcfg, dict):
            if rcfg.get("auth_type") != "serviceAccount":
                errors.append(f"{label}: receivers.{rname}.auth_type must be 'serviceAccount', got {rcfg.get('auth_type')!r}")
            if rcfg.get("ca_file") != SA_CA:
                errors.append(f"{label}: receivers.{rname}.ca_file must be {SA_CA!r}, got {rcfg.get('ca_file')!r}")
            set_flags.append(f"--set=receivers.{rname}.auth_type=none")
            set_flags.append(f"--set=receivers.{rname}.ca_file={fixtures.ca_crt}")

    for pname, pcfg in processors.items():
        if (pname == "k8sattributes" or pname.startswith("k8sattributes/")) and isinstance(pcfg, dict):
            if pcfg.get("auth_type") != "serviceAccount":
                errors.append(f"{label}: processors.{pname}.auth_type must be 'serviceAccount', got {pcfg.get('auth_type')!r}")
            set_flags.append(f"--set=processors.{pname}.auth_type=kubeConfig")
            env["KUBECONFIG"] = str(fixtures.kubeconfig)

    if errors:
        return errors

    text_to_validate = cfg.text
    if prom_sa_token_count:
        token_yaml = json.dumps(str(fixtures.token))
        text_to_validate, replaced = CRED_FILE_LINE.subn(lambda m: f"{m.group(1)}{token_yaml}", cfg.text)
        if replaced != prom_sa_token_count:
            return [
                f"{label}: expected {prom_sa_token_count} ServiceAccount credentials_file occurrence(s), replaced {replaced}"
            ]

    with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as tmp:
        tmp.write(text_to_validate)
        tmp.flush()
        res = subprocess.run(
            [binary, "validate", f"--config=file:{tmp.name}", *set_flags],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
    if res.returncode != 0:
        detail = (res.stderr or res.stdout).strip()
        return [f"{label}: otelcol-contrib validate failed (exit {res.returncode}):\n{detail}"]
    return []


def validate_manifests(paths, binary=None):
    """Discover and validate all collector configs across manifest file paths (at least one per file)."""
    binary = binary or otelcol_binary()
    all_configs = []
    all_errors = []
    for raw in paths:
        path = pathlib.Path(raw)
        docs = [d for d in yaml.safe_load_all(path.read_text(encoding="utf-8")) if isinstance(d, dict) and d.get("kind")]
        found, errs = discover_configs(docs, str(raw))
        all_configs.extend(found)
        all_errors.extend(errs)
        if not found and not errs:
            all_errors.append(f"{raw}: found zero collector configs")
    if all_configs:
        with tempfile.TemporaryDirectory() as td:
            fixtures = make_fixtures(pathlib.Path(td))
            for cfg in all_configs:
                all_errors.extend(validate_config(cfg, binary, fixtures))
    return all_configs, all_errors


def main(argv):
    if not argv:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        configs, errors = validate_manifests(argv)
    except (OSError, RuntimeError, yaml.YAMLError) as err:
        print(f"otelcol_validate: {err}", file=sys.stderr)
        return 2
    for err in errors:
        print(f"ERROR: {err}", file=sys.stderr)
    if errors:
        print(f"otelcol_validate: {len(errors)} error(s) across {len(configs)} collector config(s)", file=sys.stderr)
        return 1
    for cfg in configs:
        print(f"otelcol_validate: ok {cfg.source} {cfg.kind} {cfg.namespace}/{cfg.workload} ({cfg.configmap}/{cfg.key})")
    print(f"otelcol_validate: {len(configs)} collector config(s) valid")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
