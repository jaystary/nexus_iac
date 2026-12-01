#!/usr/bin/env python3
"""Offline guard tests for the Keycloak readiness before_hook in infra/zentrale/keycloak (issue #8).

Live rollout and restore behaviour against AWS EKS + Keycloak is proven on the probe (B1.4/B1.6). Offline tests cover:
- Terragrunt render config: terragrunt render --json succeeds offline (KUBECONFIG=/dev/null, KEYCLOAK_PROXY unset) and
  renders before_hook "keycloak_ready" on plan/apply/destroy/refresh invoking wait_ready.py without touching state, and
  passes --skip-rollout-wait only on teardown so a degraded 1/2 installation can still be destroyed.
- Access rule (no secret held): wait_ready.py never reads Kubernetes Secrets, never accepts a CA override env var, never
  calls get-secret-value, scrubs proxy env vars from kubectl, and never disables TLS certificate or hostname verification.
- Input lint: strict loopback-only proxy URL validation, integer env var validation, fail-fast on empty KEYCLOAK_PROXY.
- Rollout & CA selection guards: partial rollout (1/2 pods under maxUnavailable=1) and scaled-to-0 Deployments are never
  treated as rolled out; KEYCLOAK_WAIT_TIMEOUT=0 still executes one check; public CA extraction selects only the single
  issued CertificateRequest matching uid and revision and rejects corrupt base64/JSON safely.
- Local loopback CONNECT proxy + TLS OIDC probe: retries past transient EOF and passes on verified HTTP 200; fails fast
  on certificate mismatch or proxy 403 refusal.
"""
import base64
import hashlib
import http.server
import importlib.util
import json
import os
import pathlib
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[2]
WAIT_PY = HERE / "wait_ready.py"
PROXY_PY = ROOT / "infra" / "zentrale" / "wurzel" / "keycloak_proxy.py"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


wait_ready = _load("keycloak_wait_ready", WAIT_PY)
keycloak_proxy = _load("keycloak_proxy", PROXY_PY)


def make_self_signed_cert(tmp_dir, cn="keycloak.zentrale.svc.cluster.local"):
    cert = pathlib.Path(tmp_dir) / f"{cn}.crt"
    key = pathlib.Path(tmp_dir) / f"{cn}.key"
    subprocess.run(
        [
            "openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
            "-nodes", "-days", "1", "-subj", f"/CN={cn}",
            "-addext", f"subjectAltName=DNS:{cn}",
            "-keyout", str(key), "-out", str(cert),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return cert, key


class KeycloakWaitReadyGuardTest(unittest.TestCase):
    def test_terragrunt_renders_keycloak_ready_before_hook_offline(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("AWS_") and k != "KEYCLOAK_PROXY"}
        env.update(
            INSTALLATION="nordwind",
            KUBECONFIG="/dev/null",
            AWS_EC2_METADATA_DISABLED="true",
            AWS_ACCESS_KEY_ID="none",
            AWS_SECRET_ACCESS_KEY="none",
        )
        run = subprocess.run(
            ["terragrunt", "render", "--json", "--non-interactive", "--no-tips"],
            cwd=HERE,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        rendered = json.loads(run.stdout)
        hooks = rendered["terraform"]["before_hook"]
        self.assertIn("keycloak_ready", hooks)
        hook = hooks["keycloak_ready"]
        self.assertEqual(hook["commands"], ["plan", "apply", "destroy", "refresh"])
        execute = hook["execute"]
        self.assertEqual(execute[0], "python3")
        self.assertTrue(execute[1].endswith("/infra/zentrale/keycloak/wait_ready.py"), execute[1])
        self.assertIn("--installation", execute)
        self.assertIn("nordwind", execute)
        self.assertIn("--host", execute)
        self.assertIn("keycloak.zentrale.svc.cluster.local", execute)
        self.assertIn("--proxy", execute)
        self.assertNotIn("--skip-rollout-wait", execute)
        # No after_hook touching state.
        self.assertFalse(rendered["terraform"].get("after_hook"))

    def test_terragrunt_teardown_passes_skip_rollout_wait(self):
        # Verify destroy passes --skip-rollout-wait while normal plan does not, using a fake tofu binary offline.
        probe = "kcwaittest"
        manifest = ROOT / "infra" / "installationen" / f"{probe}.yaml"
        cache = pathlib.Path.home() / ".cache" / "terragrunt-units" / hashlib.sha1(str(ROOT).encode()).hexdigest()[:8] / probe
        src = (ROOT / "infra" / "installationen" / "nordwind.yaml").read_text(encoding="utf-8")
        manifest.write_text(
            src.replace("  name: nordwind\n", f"  name: {probe}\n").replace("  lebensdauer: dauerhaft\n", '  lebensdauer: "2099-01-01"\n'),
            encoding="utf-8",
        )
        try:
            with tempfile.TemporaryDirectory() as tmp:
                tofu = pathlib.Path(tmp) / "tofu"
                tofu.write_text('#!/bin/sh\ncase "$1" in version|-version|--version) echo "OpenTofu v1.12.12"; exit 0;; esac\nexit 0\n', encoding="utf-8")
                tofu.chmod(0o755)
                env = {k: v for k, v in os.environ.items() if not k.startswith("AWS_") and k != "KEYCLOAK_PROXY"}
                env.update(
                    INSTALLATION=probe,
                    KUBECONFIG="/dev/null",
                    AWS_EC2_METADATA_DISABLED="true",
                    AWS_ACCESS_KEY_ID="none",
                    AWS_SECRET_ACCESS_KEY="none",
                )
                # Without KEYCLOAK_PROXY and without a cluster context, teardown still invokes the hook and fails fast before tofu runs.
                run = subprocess.run(
                    ["terragrunt", "run", "--no-auto-init", "--tf-path", str(tofu), "--non-interactive",
                     "--no-tips", "--log-level", "error", "--", "plan", "-destroy"],
                    cwd=HERE,
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertNotEqual(run.returncode, 0)
                self.assertIn("keycloak-ready:", run.stderr + run.stdout)
                # Confirm the HCL expression binds --skip-rollout-wait strictly to include.root.locals.zerstoeren.
                hcl = (HERE / "terragrunt.hcl").read_text(encoding="utf-8")
                self.assertIn('include.root.locals.zerstoeren ? ["--skip-rollout-wait"] : []', hcl)
        finally:
            manifest.unlink(missing_ok=True)
            shutil.rmtree(cache, ignore_errors=True)

    def test_no_secret_reads_ca_override_or_insecure_tls_in_wait_ready(self):
        src = WAIT_PY.read_text(encoding="utf-8")
        # Never read Kubernetes Secrets, Secrets Manager values, or a CA file override from env.
        self.assertNotRegex(src, r"\bget-secret-value\b")
        self.assertNotRegex(src, r'"secrets?"')
        self.assertNotIn("KEYCLOAK_CA_FILE", src)
        self.assertNotIn("CERT_NONE", src)
        self.assertNotIn("check_hostname = False", src)
        self.assertIn("ssl.CERT_REQUIRED", src)
        self.assertIn("check_hostname = True", src)

    def test_kubectl_env_scrubs_proxy_variables(self):
        saved = {k: os.environ.get(k) for k in wait_ready.PROXY_ENV_KEYS}
        try:
            for k in wait_ready.PROXY_ENV_KEYS:
                os.environ[k] = "http://127.0.0.1:9999"
            cleaned = wait_ready._kubectl_env()
            for k in wait_ready.PROXY_ENV_KEYS:
                self.assertNotIn(k, cleaned)
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_proxy_and_env_int_validation(self):
        self.assertEqual(wait_ready.parse_proxy("http://127.0.0.1:18443"), ("127.0.0.1", 18443))
        self.assertEqual(wait_ready.parse_proxy("http://localhost:8080/"), ("localhost", 8080))
        self.assertEqual(wait_ready.parse_proxy("http://[::1]:8080"), ("::1", 8080))
        for bad in (
            "",
            "https://127.0.0.1:8443",
            "http://10.0.0.1:8443",
            "http://example.invalid:8443",
            "http://user:pass@127.0.0.1:8443",
            "http://127.0.0.1:8443/path",
            "http://127.0.0.1",
            "http://127.0.0.1:0",
            "http://127.0.0.1:70000",
        ):
            with self.assertRaises(ValueError, msg=bad):
                wait_ready.parse_proxy(bad)

        old_t = os.environ.pop("KEYCLOAK_WAIT_TIMEOUT", None)
        old_i = os.environ.pop("KEYCLOAK_WAIT_INTERVAL", None)
        try:
            self.assertEqual(wait_ready.parse_env_int("KEYCLOAK_WAIT_TIMEOUT", 300, positive=False), 300)
            os.environ["KEYCLOAK_WAIT_TIMEOUT"] = "0"
            self.assertEqual(wait_ready.parse_env_int("KEYCLOAK_WAIT_TIMEOUT", 300, positive=False), 0)
            os.environ["KEYCLOAK_WAIT_INTERVAL"] = "0"
            with self.assertRaises(ValueError):
                wait_ready.parse_env_int("KEYCLOAK_WAIT_INTERVAL", 5, positive=True)
            for bad_int in ("08", "-1", "abc", "5.0"):
                os.environ["KEYCLOAK_WAIT_TIMEOUT"] = bad_int
                with self.assertRaises(ValueError, msg=bad_int):
                    wait_ready.parse_env_int("KEYCLOAK_WAIT_TIMEOUT", 300, positive=False)
        finally:
            os.environ.pop("KEYCLOAK_WAIT_TIMEOUT", None)
            os.environ.pop("KEYCLOAK_WAIT_INTERVAL", None)
            if old_t is not None:
                os.environ["KEYCLOAK_WAIT_TIMEOUT"] = old_t
            if old_i is not None:
                os.environ["KEYCLOAK_WAIT_INTERVAL"] = old_i

    def test_empty_proxy_fails_fast(self):
        rc = wait_ready.main(["--installation", "nordwind", "--proxy", ""])
        self.assertEqual(rc, 1)

    def test_k8s_not_found_does_not_misclassify_exec_not_found(self):
        self.assertTrue(wait_ready._is_k8s_not_found('Error from server (NotFound): deployments.apps "keycloak" not found'))
        self.assertFalse(wait_ready._is_k8s_not_found('exec: "aws": executable file not found in $PATH'))

    def test_deployment_rollout_rejects_partial_bool_missing_gen_and_zero_replicas(self):
        # Helm considers replicas=2, maxUnavailable=1 ready at 1/2 updated pods; wait_ready must wait for 2/2.
        partial = {
            "metadata": {"generation": 3},
            "spec": {"replicas": 2},
            "status": {"observedGeneration": 3, "replicas": 2, "updatedReplicas": 1, "availableReplicas": 1},
        }
        self.assertFalse(wait_ready.deployment_rolled_out(partial))
        stale_gen = {
            "metadata": {"generation": 4},
            "spec": {"replicas": 2},
            "status": {"observedGeneration": 3, "replicas": 2, "updatedReplicas": 2, "availableReplicas": 2},
        }
        self.assertFalse(wait_ready.deployment_rolled_out(stale_gen))
        missing_gen = {
            "metadata": {},
            "spec": {"replicas": 2},
            "status": {"replicas": 2, "updatedReplicas": 2, "availableReplicas": 2},
        }
        self.assertFalse(wait_ready.deployment_rolled_out(missing_gen))
        bool_replicas = {
            "metadata": {"generation": 1},
            "spec": {"replicas": True},
            "status": {"observedGeneration": 1, "replicas": 1, "updatedReplicas": 1, "availableReplicas": 1},
        }
        self.assertFalse(wait_ready.deployment_rolled_out(bool_replicas))
        zero_replicas = {
            "metadata": {"generation": 1},
            "spec": {"replicas": 0},
            "status": {"observedGeneration": 1, "replicas": 0, "updatedReplicas": 0, "availableReplicas": 0},
        }
        self.assertFalse(wait_ready.deployment_rolled_out(zero_replicas))
        extra_old_pod = {
            "metadata": {"generation": 4},
            "spec": {"replicas": 2},
            "status": {"observedGeneration": 4, "replicas": 3, "updatedReplicas": 2, "availableReplicas": 2},
        }
        self.assertFalse(wait_ready.deployment_rolled_out(extra_old_pod))
        complete = {
            "metadata": {"generation": 4},
            "spec": {"replicas": 2},
            "status": {"observedGeneration": 4, "replicas": 2, "updatedReplicas": 2, "availableReplicas": 2},
        }
        self.assertTrue(wait_ready.deployment_rolled_out(complete))

    def test_extract_keycloak_ca_matches_exact_uid_and_revision_and_rejects_bad_base64(self):
        ca_pem = "-----BEGIN CERTIFICATE-----\nTEST\n-----END CERTIFICATE-----\n"
        ca_b64 = base64.b64encode(ca_pem.encode()).decode()
        cert = {"metadata": {"uid": "uid-1"}, "status": {"revision": 2}}
        reqs = {
            "items": [
                {"metadata": {"ownerReferences": [{"uid": "uid-1"}], "annotations": {"cert-manager.io/certificate-revision": "1"}}, "status": {"ca": ca_b64}},
                {"metadata": {"ownerReferences": [{"uid": "uid-other"}], "annotations": {"cert-manager.io/certificate-revision": "2"}}, "status": {"ca": ca_b64}},
                {"metadata": {"ownerReferences": [{"uid": "uid-1"}], "annotations": {"cert-manager.io/certificate-revision": "2"}}, "status": {"ca": ca_b64}},
            ]
        }
        self.assertEqual(wait_ready.extract_keycloak_ca(cert, reqs), ca_pem)
        # Missing, duplicate, or invalid base64 requests return None instead of crashing.
        self.assertIsNone(wait_ready.extract_keycloak_ca(cert, {"items": reqs["items"][:2]}))
        self.assertIsNone(wait_ready.extract_keycloak_ca(cert, {"items": reqs["items"] + [reqs["items"][2]]}))
        bad_b64 = {"items": [{"metadata": {"ownerReferences": [{"uid": "uid-1"}], "annotations": {"cert-manager.io/certificate-revision": "2"}}, "status": {"ca": "!!!not-base64!!!"}}]}
        self.assertIsNone(wait_ready.extract_keycloak_ca(cert, bad_b64))

    def test_teardown_absent_vs_present_and_non_teardown_not_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            mode_file = pathlib.Path(tmp) / "mode"
            fake_kubectl = pathlib.Path(tmp) / "kubectl"
            fake_kubectl.write_text(
                f"#!{sys.executable}\n"
                + textwrap.dedent(
                    f"""\
                    import json, pathlib, sys
                    args = sys.argv[1:]
                    mode = pathlib.Path({str(mode_file)!r}).read_text().strip()
                    if args[:4] == ["--context=nordwind", "-n", "zentrale", "get"] and args[4] == "deployment":
                        if mode == "dep-not-found":
                            print('Error from server (NotFound): deployments.apps "keycloak" not found', file=sys.stderr)
                            sys.exit(1)
                        print(json.dumps({{
                            "metadata": {{"generation": 2}},
                            "spec": {{"replicas": 2}},
                            "status": {{"observedGeneration": 2, "replicas": 2, "updatedReplicas": 2, "availableReplicas": 2}},
                        }}))
                        sys.exit(0)
                    if args[:4] == ["--context=nordwind", "-n", "zentrale", "get"] and args[4] == "certificate.cert-manager.io":
                        if mode == "cert-not-found":
                            print('Error from server (NotFound): certificates.cert-manager.io "keycloak-tls" not found', file=sys.stderr)
                            sys.exit(1)
                        print(json.dumps({{"metadata": {{"uid": "u1"}}, "status": {{"revision": 1}}}}))
                        sys.exit(0)
                    sys.exit(1)
                    """
                ),
                encoding="utf-8",
            )
            fake_kubectl.chmod(0o755)
            sub_env = {**os.environ, "PATH": f"{tmp}:{os.environ.get('PATH', '')}", "KEYCLOAK_WAIT_TIMEOUT": "0"}

            # Teardown rerun when Certificate/keycloak-tls or Deployment/keycloak is already gone exits 0 even with empty proxy.
            for absent_mode in ("cert-not-found", "dep-not-found"):
                mode_file.write_text(absent_mode)
                res = subprocess.run(
                    [sys.executable, str(WAIT_PY), "--installation", "nordwind", "--proxy", "", "--skip-rollout-wait"],
                    env=sub_env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(res.returncode, 0, (absent_mode, res.stderr))
                self.assertIn("already absent during teardown", res.stderr)

            # Teardown with a malformed non-empty proxy still rejects the invalid proxy URL.
            mode_file.write_text("cert-not-found")
            bad_proxy = subprocess.run(
                [sys.executable, str(WAIT_PY), "--installation", "nordwind", "--proxy", "https://example.invalid:8443", "--skip-rollout-wait"],
                env=sub_env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(bad_proxy.returncode, 1)
            self.assertIn("KEYCLOAK_PROXY must use http://", bad_proxy.stderr)

            # Teardown while keycloak-tls still exists requires non-empty KEYCLOAK_PROXY.
            mode_file.write_text("present")
            need_proxy = subprocess.run(
                [sys.executable, str(WAIT_PY), "--installation", "nordwind", "--proxy", "", "--skip-rollout-wait"],
                env=sub_env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(need_proxy.returncode, 1)
            self.assertIn("KEYCLOAK_PROXY is unset", need_proxy.stderr)

            # Non-teardown NotFound still fails fast even with a valid loopback proxy.
            mode_file.write_text("cert-not-found")
            non_td = subprocess.run(
                [sys.executable, str(WAIT_PY), "--installation", "nordwind", "--proxy", "http://127.0.0.1:18443"],
                env=sub_env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(non_td.returncode, 1)
            self.assertIn("Certificate keycloak-tls in namespace zentrale does not exist yet", non_td.stderr)

    def test_timeout_zero_and_scaled_to_zero_cli_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            cert, key = make_self_signed_cert(tmp)
            ca_b64 = base64.b64encode(cert.read_bytes()).decode()

            class Handler(http.server.BaseHTTPRequestHandler):
                def do_GET(self):
                    payload = json.dumps({
                        "issuer": "https://keycloak.zentrale.svc.cluster.local:8443/realms/master",
                        "token_endpoint": "https://keycloak.zentrale.svc.cluster.local:8443/realms/master/protocol/openid-connect/token",
                    }).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)

                def log_message(self, fmt, *args):
                    pass

            httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            srv_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            srv_ctx.load_cert_chain(certfile=str(cert), keyfile=str(key))
            httpd.socket = srv_ctx.wrap_socket(httpd.socket, server_side=True)
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            proxy = keycloak_proxy.server(httpd.server_address[1])
            threading.Thread(target=proxy.serve_forever, daemon=True).start()
            proxy_url = f"http://127.0.0.1:{proxy.server_address[1]}"

            mode_file = pathlib.Path(tmp) / "mode"
            fake_kubectl = pathlib.Path(tmp) / "kubectl"
            fake_kubectl.write_text(
                f"#!{sys.executable}\n"
                + textwrap.dedent(
                    f"""\
                    import json, pathlib, sys
                    args = sys.argv[1:]
                    mode = pathlib.Path({str(mode_file)!r}).read_text().strip()
                    if args[:4] == ["--context=nordwind", "-n", "zentrale", "get"] and args[4] == "deployment":
                        reps = 0 if mode == "zero" else 2
                        print(json.dumps({{
                            "metadata": {{"generation": 2}},
                            "spec": {{"replicas": reps}},
                            "status": {{"observedGeneration": 2, "replicas": reps, "updatedReplicas": reps, "availableReplicas": reps}},
                        }}))
                        sys.exit(0)
                    if args[:4] == ["--context=nordwind", "-n", "zentrale", "get"] and args[4] == "certificate.cert-manager.io":
                        print(json.dumps({{"metadata": {{"uid": "u1"}}, "status": {{"revision": 1}}}}))
                        sys.exit(0)
                    if args[:4] == ["--context=nordwind", "-n", "zentrale", "get"] and args[4] == "certificaterequests.cert-manager.io":
                        print(json.dumps({{"items": [{{"metadata": {{"ownerReferences": [{{"uid": "u1"}}], "annotations": {{"cert-manager.io/certificate-revision": "1"}}}}, "status": {{"ca": {ca_b64!r}}}}}]}}))
                        sys.exit(0)
                    sys.exit(1)
                    """
                ),
                encoding="utf-8",
            )
            fake_kubectl.chmod(0o755)
            sub_env = {**os.environ, "PATH": f"{tmp}:{os.environ.get('PATH', '')}", "KEYCLOAK_WAIT_TIMEOUT": "0"}
            try:
                # KEYCLOAK_WAIT_TIMEOUT=0 still executes one full check and succeeds when ready.
                mode_file.write_text("ready")
                ok = subprocess.run(
                    [sys.executable, str(WAIT_PY), "--installation", "nordwind", "--proxy", proxy_url],
                    env=sub_env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(ok.returncode, 0, ok.stderr)

                # Scaled-to-0 Deployment fails fast instead of passing kubectl rollout status.
                mode_file.write_text("zero")
                zero = subprocess.run(
                    [sys.executable, str(WAIT_PY), "--installation", "nordwind", "--proxy", proxy_url],
                    env={**sub_env, "KEYCLOAK_WAIT_TIMEOUT": "10"},
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(zero.returncode, 1)
                self.assertIn("scaled to 0 replicas", zero.stderr)

                # --skip-rollout-wait skips Deployment rollout check (teardown path) and still verifies CA + OIDC 200.
                skip = subprocess.run(
                    [sys.executable, str(WAIT_PY), "--installation", "nordwind", "--proxy", proxy_url, "--skip-rollout-wait"],
                    env=sub_env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(skip.returncode, 0, skip.stderr)
            finally:
                proxy.shutdown()
                proxy.server_close()
                httpd.shutdown()
                httpd.server_close()

    def test_wait_for_oidc_retries_eof_and_verifies_tls_through_connect_proxy(self):
        with tempfile.TemporaryDirectory() as tmp:
            cert, key = make_self_signed_cert(tmp)
            other_cert, _ = make_self_signed_cert(tmp, cn="other.example.invalid")
            ca_pem = cert.read_text(encoding="utf-8")
            wrong_ca_pem = other_cert.read_text(encoding="utf-8")

            attempts = {"n": 0}

            class Handler(http.server.BaseHTTPRequestHandler):
                def do_GET(self):
                    attempts["n"] += 1
                    if attempts["n"] == 1:
                        # Simulate a pod shutting down mid-request (unexpected EOF).
                        self.connection.close()
                        return
                    if self.path == wait_ready.DISCOVERY_PATH:
                        payload = json.dumps({
                            "issuer": "https://keycloak.zentrale.svc.cluster.local:8443/realms/master",
                            "token_endpoint": "https://keycloak.zentrale.svc.cluster.local:8443/realms/master/protocol/openid-connect/token",
                        }).encode()
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(payload)))
                        self.end_headers()
                        self.wfile.write(payload)
                        return
                    self.send_response(404)
                    self.end_headers()

                def log_message(self, fmt, *args):
                    pass

            httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            srv_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            srv_ctx.load_cert_chain(certfile=str(cert), keyfile=str(key))
            httpd.socket = srv_ctx.wrap_socket(httpd.socket, server_side=True)
            threading.Thread(target=httpd.serve_forever, daemon=True).start()

            proxy = keycloak_proxy.server(httpd.server_address[1])
            threading.Thread(target=proxy.serve_forever, daemon=True).start()
            proxy_port = proxy.server_address[1]
            proxy_url = f"http://127.0.0.1:{proxy_port}"
            try:
                # Retries past the first EOF and succeeds on attempt 2.
                wait_ready.wait_for_oidc(
                    proxy_url, "127.0.0.1", proxy_port,
                    "keycloak.zentrale.svc.cluster.local", 8443,
                    ca_pem, "nordwind", time.monotonic() + 10.0, 0.1,
                )
                self.assertEqual(attempts["n"], 2)

                # Wrong CA fails fast without waiting until deadline.
                start = time.monotonic()
                with self.assertRaises(RuntimeError) as ctx_err:
                    wait_ready.wait_for_oidc(
                        proxy_url, "127.0.0.1", proxy_port,
                        "keycloak.zentrale.svc.cluster.local", 8443,
                        wrong_ca_pem, "nordwind", time.monotonic() + 30.0, 1.0,
                    )
                self.assertIn("TLS verification failed", str(ctx_err.exception))
                self.assertLess(time.monotonic() - start, 5.0)

                # Proxy 403 refusal for a disallowed host fails fast without waiting.
                start = time.monotonic()
                with self.assertRaises(RuntimeError) as proxy_err:
                    wait_ready.wait_for_oidc(
                        proxy_url, "127.0.0.1", proxy_port,
                        "other.example.invalid", 8443,
                        ca_pem, "nordwind", time.monotonic() + 30.0, 1.0,
                    )
                self.assertIn("refused CONNECT", str(proxy_err.exception))
                self.assertLess(time.monotonic() - start, 5.0)
            finally:
                proxy.shutdown()
                proxy.server_close()
                httpd.shutdown()
                httpd.server_close()


def _extract_tf_block(text, header_re):
    m = re.search(header_re, text, re.M)
    if not m:
        return None
    depth, start = 0, m.end() - 1
    for i in range(start, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return text[m.start():i + 1]
    return None


class KeycloakFgapV2RootContractTest(unittest.TestCase):
    """Contract guards for Keycloak 26.8.2 FGAP v2 least-privilege controller & Stream-lead permissions in main.tf."""

    def _main_tf_code(self):
        raw = (HERE / "main.tf").read_text(encoding="utf-8")
        return "\n".join(line for line in raw.splitlines() if not line.lstrip().startswith("#"))

    def test_controller_roles_and_negative_realm_management_invariants(self):
        tf = self._main_tf_code()
        # Positive: module "fgap" is wired and enforced by a fail-closed precondition on keycloak_realm.realm.
        fgap_mod = _extract_tf_block(tf, r'module\s+"fgap"\s*\{')
        self.assertIsNotNone(fgap_mod)
        self.assertIn('source         = "./fgap"', fgap_mod)
        realm = _extract_tf_block(tf, r'resource\s+"keycloak_realm"\s+"realm"\s*\{')
        self.assertIsNotNone(realm)
        self.assertIn("admin_permissions_enabled = true", realm)
        self.assertIn("condition     = module.fgap.valid", realm)
        # Rollout safety: keep oidc-usermodel-client-role-mapper until controller image rollout finishes moving MCP clients.
        self.assertIn(
            'allowedProtocolMapperTypesForClientAdministrators = '
            '"oidc-audience-mapper,oidc-group-membership-mapper,oidc-hardcoded-claim-mapper,'
            'oidc-usermodel-client-role-mapper,oidc-usermodel-property-mapper"',
            realm,
        )

        # Positive: query-groups is attached to controller SA alongside manage-clients and manage-identity-providers,
        # and mapped onto kc-admin-api via admin_api_lead (zero duplicate mapper on admin_api).
        sa_role = _extract_tf_block(tf, r'resource\s+"keycloak_openid_client_service_account_role"\s+"controller"\s*\{')
        self.assertIsNotNone(sa_role)
        self.assertIn("module.fgap.controller_roles", sa_role)
        self.assertIn('data.keycloak_role.query_groups[0].name', sa_role)
        admin_api_role = _extract_tf_block(tf, r'data\s+"keycloak_role"\s+"admin_api"\s*\{')
        self.assertIsNotNone(admin_api_role)
        self.assertIn("module.fgap.controller_base_roles", admin_api_role)
        admin_api_lead = _extract_tf_block(tf, r'resource\s+"keycloak_generic_role_mapper"\s+"admin_api_lead"\s*\{')
        self.assertIsNotNone(admin_api_lead)
        self.assertIn("data.keycloak_role.query_groups[0].id", admin_api_lead)

        # Negative: zero forbidden realm-management roles or member-management scopes in main.tf.
        for forbidden in (
            "manage-groups", "manage-users", "manage-realm", "manage-authorization", "realm-admin",
            "view-users", "query-users", "view-realm", "impersonation",
            "manage-members", "manage-membership", "impersonate-members",
        ):
            self.assertNotIn(forbidden, tf)

    def test_fgap_v2_policies_and_split_permissions(self):
        tf = self._main_tf_code()

        # Dedicated controller SA user policy on admin-permissions driven by module.fgap.
        ctrl_sa = _extract_tf_block(tf, r'resource\s+"keycloak_openid_client_user_policy"\s+"controller_sa"\s*\{')
        self.assertIsNotNone(ctrl_sa)
        self.assertIn("name               = module.fgap.controller_sa_policy_name", ctrl_sa)
        self.assertIn('logic              = "POSITIVE"', ctrl_sa)
        self.assertIn('decision_strategy  = "UNANIMOUS"', ctrl_sa)
        self.assertIn("users              = [keycloak_openid_client.controller.service_account_user_id]", ctrl_sa)
        self.assertIn("resource_server_id = data.keycloak_saml_client.admin_permissions[0].id", ctrl_sa)

        # Group policy names driven by module.fgap.
        grp_lead = _extract_tf_block(tf, r'resource\s+"keycloak_openid_client_group_policy"\s+"stream_lead"\s*\{')
        self.assertIsNotNone(grp_lead)
        self.assertIn("name               = module.fgap.stream_lead_policy_names[each.key]", grp_lead)
        grp_factory = _extract_tf_block(tf, r'resource\s+"keycloak_openid_client_group_policy"\s+"factory_leads"\s*\{')
        self.assertIsNotNone(grp_factory)
        self.assertIn("name               = module.fgap.factory_leads_policy_names[each.key]", grp_factory)

        # AFFIRMATIVE aggregate policies combining leads + controller_sa on ebene1 and ebene2 view.
        agg_factory = _extract_tf_block(tf, r'resource\s+"keycloak_openid_client_aggregate_policy"\s+"factory_view"\s*\{')
        self.assertIsNotNone(agg_factory)
        self.assertIn("name               = module.fgap.factory_view_agg_policy_names[each.key]", agg_factory)
        self.assertIn('decision_strategy  = "AFFIRMATIVE"', agg_factory)
        self.assertIn("keycloak_openid_client_group_policy.factory_leads[each.key].id", agg_factory)
        self.assertIn("keycloak_openid_client_user_policy.controller_sa[0].id", agg_factory)

        agg_stream = _extract_tf_block(tf, r'resource\s+"keycloak_openid_client_aggregate_policy"\s+"stream_ebene2_view"\s*\{')
        self.assertIsNotNone(agg_stream)
        self.assertIn("name               = module.fgap.stream_ebene2_view_agg_policy_names[each.key]", agg_stream)
        self.assertIn('decision_strategy  = "AFFIRMATIVE"', agg_stream)
        self.assertIn("keycloak_openid_client_group_policy.stream_lead[each.key].id", agg_stream)
        self.assertIn("keycloak_openid_client_user_policy.controller_sa[0].id", agg_stream)

        # All five keycloak_group_admin_permissions blocks: driven directly from module.fgap.permissions, zero /forgejo.
        perm_names = re.findall(r'resource\s+"keycloak_group_admin_permissions"\s+"([a-z0-9_]+)"\s*\{', tf)
        self.assertEqual(
            set(perm_names),
            {"factory_view", "stream_lead", "stream_ebene2_view", "stream_lead_members", "stream_controller_manage"},
        )
        for name in perm_names:
            block = _extract_tf_block(tf, rf'resource\s+"keycloak_group_admin_permissions"\s+"{name}"\s*\{{')
            self.assertIsNotNone(block, name)
            key = f'module.fgap.permissions["{name}:${{each.key}}"]'
            self.assertIn(f"name              = {key}.name", block, name)
            self.assertIn(f"decision_strategy = {key}.decision_strategy", block, name)
            self.assertIn(f"scopes            = {key}.scopes", block, name)
            self.assertIn(f"for p in {key}.group_paths :", block, name)
            self.assertNotIn("forgejo", block, name)

        factory_view = _extract_tf_block(tf, r'resource\s+"keycloak_group_admin_permissions"\s+"factory_view"\s*\{')
        self.assertIn("keycloak_openid_client_aggregate_policy.factory_view[each.key].id", factory_view)
        self.assertIn("keycloak_group.ebene1[p].id", factory_view)
        self.assertNotIn("ebene2", factory_view)
        self.assertNotIn("blatt", factory_view)

        stream_lead = _extract_tf_block(tf, r'resource\s+"keycloak_group_admin_permissions"\s+"stream_lead"\s*\{')
        self.assertIn("keycloak_openid_client_group_policy.stream_lead[each.key].id", stream_lead)
        self.assertIn("keycloak_group.blatt[p].id", stream_lead)
        self.assertIn("depends_on        = [keycloak_openid_client_aggregate_policy.stream_ebene2_view]", stream_lead)
        self.assertNotIn("keycloak_group.ebene2", stream_lead)
        self.assertNotIn("controller_sa", stream_lead)

        stream_view = _extract_tf_block(tf, r'resource\s+"keycloak_group_admin_permissions"\s+"stream_ebene2_view"\s*\{')
        self.assertIn("keycloak_openid_client_aggregate_policy.stream_ebene2_view[each.key].id", stream_view)
        self.assertIn("keycloak_group.ebene2[p].id", stream_view)
        self.assertIn("depends_on = [keycloak_group_admin_permissions.stream_lead]", stream_view)
        self.assertNotIn("blatt", stream_view)

        stream_members = _extract_tf_block(tf, r'resource\s+"keycloak_group_admin_permissions"\s+"stream_lead_members"\s*\{')
        self.assertIn("keycloak_openid_client_group_policy.stream_lead[each.key].id", stream_members)
        self.assertIn("keycloak_group.ebene2[p].id", stream_members)
        self.assertIn("depends_on = [keycloak_group_admin_permissions.stream_lead]", stream_members)
        self.assertNotIn("controller_sa", stream_members)
        self.assertNotIn("blatt", stream_members)

        stream_manage = _extract_tf_block(tf, r'resource\s+"keycloak_group_admin_permissions"\s+"stream_controller_manage"\s*\{')
        self.assertIn("keycloak_openid_client_user_policy.controller_sa[0].id", stream_manage)
        self.assertIn("keycloak_group.ebene2[p].id", stream_manage)
        self.assertNotIn("stream_lead", stream_manage)
        self.assertNotIn("blatt", stream_manage)
        self.assertNotIn("ebene1", stream_manage)

    def test_terragrunt_permanent_prevent_destroy_covers_fgap_v2_resources(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("AWS_")}
        env.update(
            INSTALLATION="nordwind",
            KEYCLOAK_PROXY="http://127.0.0.1:18443",
            KUBECONFIG="/dev/null",
            TG_NO_COLOR="true",
            AWS_EC2_METADATA_DISABLED="true",
            AWS_ACCESS_KEY_ID="none",
            AWS_SECRET_ACCESS_KEY="none",
        )
        run = subprocess.run(
            ["terragrunt", "render", "--no-dependency-outputs", "--json", "--non-interactive", "--no-tips"],
            cwd=HERE,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        bleibt = json.loads(run.stdout)["generate"]["keycloak_bleibt"]["contents"]
        for expected in (
            'resource "keycloak_openid_client_user_policy" "controller_sa"',
            'resource "keycloak_openid_client_aggregate_policy" "factory_view"',
            'resource "keycloak_openid_client_aggregate_policy" "stream_ebene2_view"',
            'resource "keycloak_group_admin_permissions" "factory_view"',
            'resource "keycloak_group_admin_permissions" "stream_lead"',
            'resource "keycloak_group_admin_permissions" "stream_ebene2_view"',
            'resource "keycloak_group_admin_permissions" "stream_lead_members"',
            'resource "keycloak_group_admin_permissions" "stream_controller_manage"',
            'resource "keycloak_generic_role_mapper" "admin_api_lead"',
        ):
            self.assertIn(expected, bleibt)


if __name__ == "__main__":
    unittest.main()
