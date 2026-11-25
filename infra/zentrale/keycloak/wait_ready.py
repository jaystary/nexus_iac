#!/usr/bin/env python3
"""Read-only readiness check before infra/zentrale/keycloak runs OpenTofu (issue #8).

Waits for Deployment/keycloak in namespace zentrale to complete its rolling update (all replicas on the current generation,
since Helm's wait returns at 1/2 pods under maxUnavailable=1; skipped on teardown so a degraded installation can still be
destroyed) and then verifies that Keycloak's master OIDC discovery endpoint answers HTTP 200 through KEYCLOAK_PROXY over
TLS verified with keycloak-tls's public CA from CertificateRequest. Reads zero Secrets and modifies zero objects.
"""
import argparse
import base64
import binascii
import http.client
import json
import os
import re
import ssl
import subprocess
import sys
import time
import urllib.parse

INSTALLATION_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
HOST_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$")
NON_NEG_INT_RE = re.compile(r"^(?:0|[1-9][0-9]*)$")
POS_INT_RE = re.compile(r"^[1-9][0-9]*$")
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
DISCOVERY_PATH = "/realms/master/.well-known/openid-configuration"
PROXY_ENV_KEYS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def parse_env_int(name, default, *, positive):
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    pattern = POS_INT_RE if positive else NON_NEG_INT_RE
    if not pattern.fullmatch(raw):
        kind = "positive" if positive else "non-negative"
        raise ValueError(f"{name} must be a {kind} decimal integer without leading zeros, got {raw!r}")
    return int(raw)


def parse_proxy(url):
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "http":
        raise ValueError(f"KEYCLOAK_PROXY must use http://, got {url!r}")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("KEYCLOAK_PROXY must not carry credentials")
    if parsed.hostname not in LOOPBACK_HOSTS:
        raise ValueError(f"KEYCLOAK_PROXY must target loopback (127.0.0.1/localhost), got {parsed.hostname!r}")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"KEYCLOAK_PROXY has an invalid port: {exc}") from exc
    if port is None or not (1 <= port <= 65535):
        raise ValueError(f"KEYCLOAK_PROXY must include a valid port, got {url!r}")
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise ValueError(f"KEYCLOAK_PROXY must be a bare host:port URL, got {url!r}")
    return parsed.hostname, port


def deployment_rolled_out(doc):
    if not isinstance(doc, dict):
        return False
    spec = doc.get("spec") or {}
    status = doc.get("status") or {}
    meta = doc.get("metadata") or {}
    replicas = spec.get("replicas")
    if replicas is None:
        replicas = 1
    if not _is_int(replicas) or replicas < 1:
        return False
    generation = meta.get("generation")
    observed = status.get("observedGeneration")
    if not _is_int(generation) or not _is_int(observed) or observed < generation:
        return False
    return (
        status.get("updatedReplicas") == replicas
        and status.get("replicas") == replicas
        and status.get("availableReplicas") == replicas
    )


def extract_keycloak_ca(cert_doc, requests_doc):
    if not isinstance(cert_doc, dict) or not isinstance(requests_doc, dict):
        return None
    meta = cert_doc.get("metadata") or {}
    status = cert_doc.get("status") or {}
    uid = meta.get("uid")
    revision = status.get("revision")
    if not uid or revision is None or isinstance(revision, bool):
        return None
    rev_str = str(revision)
    matches = []
    for item in requests_doc.get("items") or []:
        if not isinstance(item, dict):
            continue
        imeta = item.get("metadata") or {}
        owners = imeta.get("ownerReferences") or []
        ann = imeta.get("annotations") or {}
        ca_b64 = (item.get("status") or {}).get("ca") or ""
        if (
            any(isinstance(o, dict) and o.get("uid") == uid for o in owners)
            and ann.get("cert-manager.io/certificate-revision") == rev_str
            and isinstance(ca_b64, str)
            and ca_b64
        ):
            matches.append(ca_b64)
    if len(matches) != 1:
        return None
    try:
        return base64.b64decode(matches[0], validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return None


def _kubectl_env():
    # Scrub proxy variables so kubectl and its AWS exec credential plugin never dial KEYCLOAK_PROXY.
    return {k: v for k, v in os.environ.items() if k not in PROXY_ENV_KEYS}


def _kubectl(installation, *args, timeout=15):
    return subprocess.run(
        ["kubectl", f"--context={installation}", "-n", "zentrale", *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env=_kubectl_env(),
        timeout=timeout,
        check=False,
    )


def _is_k8s_not_found(stderr):
    low = stderr.lower()
    return "(notfound)" in low or "the server doesn't have a resource type" in low


def _check_teardown_absent(installation, deadline, interval):
    """Return True if Deployment/keycloak or Certificate/keycloak-tls is already absent during teardown."""
    last_err = ""
    while True:
        rem = deadline - time.monotonic()
        try:
            dep = _kubectl(installation, "get", "deployment", "keycloak", "-o", "json", timeout=min(15.0, max(2.0, rem)))
        except subprocess.TimeoutExpired:
            last_err = "kubectl get deployment/keycloak timed out"
            dep = None
        if dep is not None:
            if dep.returncode != 0:
                err = dep.stderr.strip() or f"exit {dep.returncode}"
                low = err.lower()
                if _is_k8s_not_found(err):
                    return True
                if "context" in low and "does not exist" in low:
                    raise RuntimeError(f"kubectl context {installation!r} not found: start bash infra/tunnel.sh {installation} first.")
                if "forbidden" in low or "unauthorized" in low:
                    raise RuntimeError(f"kubectl get deployment/keycloak denied: {err}")
                last_err = err
            else:
                try:
                    cert = _kubectl(
                        installation, "get", "certificate.cert-manager.io", "keycloak-tls", "-o", "json",
                        timeout=min(15.0, max(2.0, deadline - time.monotonic())),
                    )
                except subprocess.TimeoutExpired:
                    last_err = "kubectl get certificate keycloak-tls timed out"
                    cert = None
                if cert is not None:
                    if cert.returncode == 0:
                        return False
                    err = cert.stderr.strip() or f"exit {cert.returncode}"
                    low = err.lower()
                    if _is_k8s_not_found(err):
                        return True
                    if "context" in low and "does not exist" in low:
                        raise RuntimeError(f"kubectl context {installation!r} not found: start bash infra/tunnel.sh {installation} first.")
                    if "forbidden" in low or "unauthorized" in low:
                        raise RuntimeError(f"kubectl get certificate keycloak-tls failed: {err}")
                    last_err = err

        now = time.monotonic()
        if now >= deadline:
            raise RuntimeError(f"timed out checking whether zentrale/keycloak still exists during teardown: {last_err}")
        time.sleep(min(interval, max(0.0, deadline - now)))


def _is_fatal_kubectl_error(stderr):
    low = stderr.lower()
    return (
        _is_k8s_not_found(stderr)
        or ("context" in low and "does not exist" in low)
        or "forbidden" in low
        or "unauthorized" in low
    )


def wait_for_deployment_rollout(installation, deadline, interval):
    last_err = ""
    while True:
        rem = deadline - time.monotonic()
        try:
            get_res = _kubectl(installation, "get", "deployment", "keycloak", "-o", "json", timeout=min(15.0, max(2.0, rem)))
        except subprocess.TimeoutExpired:
            last_err = "kubectl get deployment/keycloak timed out"
            get_res = None
        if get_res is not None:
            if get_res.returncode == 0:
                try:
                    doc = json.loads(get_res.stdout)
                except ValueError as exc:
                    last_err = f"invalid JSON from kubectl get deployment/keycloak: {exc}"
                else:
                    replicas = (doc.get("spec") or {}).get("replicas") if isinstance(doc, dict) else None
                    if _is_int(replicas) and replicas == 0:
                        raise RuntimeError(
                            "Deployment keycloak in namespace zentrale is scaled to 0 replicas; "
                            "scale it up before running infra/zentrale/keycloak."
                        )
                    if deployment_rolled_out(doc):
                        return
                    roll_timeout = max(1, int(deadline - time.monotonic()))
                    try:
                        roll = _kubectl(
                            installation,
                            "rollout",
                            "status",
                            "deployment/keycloak",
                            f"--timeout={roll_timeout}s",
                            timeout=roll_timeout + 5,
                        )
                    except subprocess.TimeoutExpired:
                        last_err = "kubectl rollout status deployment/keycloak timed out"
                    else:
                        if roll.returncode == 0:
                            # Re-check deployment status on the next iteration instead of trusting rollout status on 0 replicas.
                            verify = _kubectl(installation, "get", "deployment", "keycloak", "-o", "json", timeout=15.0)
                            if verify.returncode == 0:
                                try:
                                    vdoc = json.loads(verify.stdout)
                                except ValueError:
                                    vdoc = None
                                if deployment_rolled_out(vdoc):
                                    return
                                if isinstance(vdoc, dict) and _is_int((vdoc.get("spec") or {}).get("replicas")) and vdoc["spec"]["replicas"] == 0:
                                    raise RuntimeError(
                                        "Deployment keycloak in namespace zentrale is scaled to 0 replicas; "
                                        "scale it up before running infra/zentrale/keycloak."
                                    )
                            last_err = "Deployment/keycloak is not yet fully rolled out"
                        else:
                            last_err = roll.stderr.strip() or roll.stdout.strip() or f"exit {roll.returncode}"
                            if _is_fatal_kubectl_error(last_err):
                                raise RuntimeError(f"Deployment/keycloak rollout check failed: {last_err}")
            else:
                err = get_res.stderr.strip() or f"exit {get_res.returncode}"
                low = err.lower()
                if _is_k8s_not_found(err):
                    raise RuntimeError("Deployment keycloak in namespace zentrale does not exist yet: apply infra/zentrale/wurzel first.")
                if "context" in low and "does not exist" in low:
                    raise RuntimeError(f"kubectl context {installation!r} not found: start bash infra/tunnel.sh {installation} first.")
                if "forbidden" in low or "unauthorized" in low:
                    raise RuntimeError(f"kubectl get deployment/keycloak denied: {err}")
                last_err = err

        now = time.monotonic()
        if now >= deadline:
            raise RuntimeError(f"timed out waiting for Deployment/keycloak rollout: {last_err}")
        time.sleep(min(interval, max(0.0, deadline - now)))


def read_keycloak_ca(installation, deadline, interval):
    last_err = "no issued CertificateRequest of the current revision yet"
    while True:
        rem = deadline - time.monotonic()
        try:
            cert_res = _kubectl(
                installation, "get", "certificate.cert-manager.io", "keycloak-tls", "-o", "json",
                timeout=min(15.0, max(2.0, rem)),
            )
        except subprocess.TimeoutExpired:
            last_err = "kubectl get certificate keycloak-tls timed out"
            cert_res = None
        if cert_res is not None:
            if cert_res.returncode != 0:
                err = cert_res.stderr.strip() or f"exit {cert_res.returncode}"
                low = err.lower()
                if _is_k8s_not_found(err):
                    raise RuntimeError("Certificate keycloak-tls in namespace zentrale does not exist yet: apply infra/zentrale/wurzel first.")
                if "forbidden" in low or "unauthorized" in low or ("context" in low and "does not exist" in low):
                    raise RuntimeError(f"kubectl get certificate keycloak-tls failed: {err}")
                last_err = err
            else:
                try:
                    cert_doc = json.loads(cert_res.stdout)
                except ValueError as exc:
                    last_err = f"invalid JSON from kubectl get certificate keycloak-tls: {exc}"
                else:
                    try:
                        req_res = _kubectl(
                            installation, "get", "certificaterequests.cert-manager.io", "-o", "json",
                            timeout=min(15.0, max(2.0, deadline - time.monotonic())),
                        )
                    except subprocess.TimeoutExpired:
                        last_err = "kubectl get certificaterequests timed out"
                        req_res = None
                    if req_res is not None:
                        if req_res.returncode == 0:
                            try:
                                reqs_doc = json.loads(req_res.stdout)
                            except ValueError as exc:
                                last_err = f"invalid JSON from kubectl get certificaterequests: {exc}"
                            else:
                                ca_pem = extract_keycloak_ca(cert_doc, reqs_doc)
                                if ca_pem:
                                    return ca_pem
                                last_err = "Certificate keycloak-tls has no single issued CertificateRequest of its current revision yet"
                        else:
                            err = req_res.stderr.strip() or f"exit {req_res.returncode}"
                            if "forbidden" in err.lower() or "unauthorized" in err.lower():
                                raise RuntimeError(f"kubectl get certificaterequests failed: {err}")
                            last_err = err

        now = time.monotonic()
        if now >= deadline:
            raise RuntimeError(
                f"timed out reading Certificate/keycloak-tls public CA ({last_err}); "
                "check kubectl -n zentrale get certificate keycloak-tls"
            )
        time.sleep(min(interval, max(0.0, deadline - now)))


def probe_oidc_once(proxy_host, proxy_port, target_host, target_port, ssl_ctx, timeout):
    conn = http.client.HTTPSConnection(proxy_host, proxy_port, timeout=timeout, context=ssl_ctx)
    try:
        conn.set_tunnel(target_host, target_port)
        conn.request("GET", DISCOVERY_PATH, headers={"Accept": "application/json", "Connection": "close"})
        resp = conn.getresponse()
        body = resp.read(65536)
        if resp.status != 200:
            raise RuntimeError(f"HTTP {resp.status} {resp.reason}")
        doc = json.loads(body.decode("utf-8"))
        if not isinstance(doc, dict):
            raise RuntimeError("discovery response is not a JSON object")
        issuer = doc.get("issuer")
        token_ep = doc.get("token_endpoint")
        if (
            not isinstance(issuer, str)
            or not issuer.endswith("/realms/master")
            or not isinstance(token_ep, str)
            or "/protocol/openid-connect/token" not in token_ep
        ):
            raise RuntimeError(f"unexpected discovery payload (issuer={issuer!r})")
    finally:
        conn.close()


def wait_for_oidc(proxy_url, proxy_host, proxy_port, target_host, target_port, ca_pem, installation, deadline, interval):
    ctx = ssl.create_default_context(cadata=ca_pem)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED

    last_err = ""
    last_notice = 0.0
    while True:
        rem = deadline - time.monotonic()
        attempt_timeout = min(10.0, max(1.0, rem))
        try:
            probe_oidc_once(proxy_host, proxy_port, target_host, target_port, ctx, attempt_timeout)
            print(f"keycloak-ready: https://{target_host}:{target_port}{DISCOVERY_PATH} -> 200", file=sys.stderr)
            return
        except ssl.SSLCertVerificationError as exc:
            raise RuntimeError(f"TLS verification failed for https://{target_host}:{target_port}: {exc}") from exc
        except OSError as exc:
            msg = str(exc)
            if "Tunnel connection failed: 403" in msg or "Tunnel connection failed: 405" in msg:
                raise RuntimeError(f"proxy {proxy_url} refused CONNECT {target_host}:{target_port}: {msg}") from exc
            last_err = msg or type(exc).__name__
        except (http.client.HTTPException, ValueError, RuntimeError) as exc:
            last_err = str(exc) or type(exc).__name__

        now = time.monotonic()
        if now >= deadline:
            raise RuntimeError(
                f"timed out waiting for https://{target_host}:{target_port}{DISCOVERY_PATH} via {proxy_url} ({last_err}). "
                f"If using a manual kubectl port-forward on service/keycloak, restart it after a Keycloak rollout or run "
                f"python3 infra/zentrale/wurzel/keycloak_proxy.py --context {installation}."
            )
        if last_notice == 0.0 or (now - last_notice) >= 30.0:
            print(
                f"keycloak-ready: waiting for https://{target_host}:{target_port} via {proxy_url} ({last_err}); "
                f"if using a manual kubectl port-forward on service/keycloak, restart it now or use "
                f"keycloak_proxy.py --context {installation}",
                file=sys.stderr,
                flush=True,
            )
            last_notice = now
        time.sleep(min(interval, max(0.0, deadline - now)))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--installation", required=True)
    parser.add_argument("--host", default="keycloak.zentrale.svc.cluster.local")
    parser.add_argument("--port", type=int, default=8443)
    parser.add_argument("--proxy", required=True)
    parser.add_argument("--skip-rollout-wait", action="store_true")
    args = parser.parse_args(argv)

    try:
        if not INSTALLATION_RE.fullmatch(args.installation):
            raise ValueError(f"invalid installation name: {args.installation!r}")
        if not HOST_RE.fullmatch(args.host):
            raise ValueError(f"invalid identity host: {args.host!r}")
        if not (1 <= args.port <= 65535):
            raise ValueError(f"invalid port: {args.port}")
        if args.proxy:
            proxy_host, proxy_port = parse_proxy(args.proxy)
        else:
            proxy_host = proxy_port = None
        timeout = parse_env_int("KEYCLOAK_WAIT_TIMEOUT", 300, positive=False)
        interval = parse_env_int("KEYCLOAK_WAIT_INTERVAL", 5, positive=True)
        deadline = time.monotonic() + timeout
        if args.skip_rollout_wait:
            # On teardown reruns after infra/zentrale/wurzel is already gone, exit 0 cleanly even without KEYCLOAK_PROXY.
            if _check_teardown_absent(args.installation, deadline, interval):
                print("keycloak-ready: zentrale/keycloak already absent during teardown; skipping readiness wait", file=sys.stderr)
                return 0
            if not args.proxy:
                raise ValueError(
                    "KEYCLOAK_PROXY is unset; start python3 infra/zentrale/wurzel/keycloak_proxy.py "
                    f"--context {args.installation} (or kubectl port-forward + keycloak_proxy.py <port>) "
                    "and pass KEYCLOAK_PROXY=http://127.0.0.1:<port>"
                )
        else:
            if not args.proxy:
                raise ValueError(
                    "KEYCLOAK_PROXY is unset; start python3 infra/zentrale/wurzel/keycloak_proxy.py "
                    f"--context {args.installation} (or kubectl port-forward + keycloak_proxy.py <port>) "
                    "and pass KEYCLOAK_PROXY=http://127.0.0.1:<port>"
                )
            wait_for_deployment_rollout(args.installation, deadline, interval)
        ca_pem = read_keycloak_ca(args.installation, deadline, interval)
        wait_for_oidc(args.proxy, proxy_host, proxy_port, args.host, args.port, ca_pem, args.installation, deadline, interval)
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"keycloak-ready: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
