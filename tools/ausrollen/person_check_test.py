#!/usr/bin/env python3
"""Offline self-test, input-validation, and planted-failure walk tests for tools/ausrollen/person_check.py (Issue #111)."""

import base64
import contextlib
import http.client
from http.cookies import SimpleCookie
import io
import json
import os
import pathlib
import re
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.parse

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import person_check  # noqa: E402


def _jwt(payload):
    hdr = person_check.b64url(b'{"alg":"RS256"}')
    body = person_check.b64url(json.dumps(payload).encode("utf-8"))
    return f"{hdr}.{body}.sig"


def _make_ca_pem(tmpdir):
    ca = pathlib.Path(tmpdir) / "ca.crt"
    key = pathlib.Path(tmpdir) / "ca.key"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
         "-nodes", "-keyout", str(key), "-out", str(ca), "-days", "1", "-subj", "/CN=fixture-stream-ca"],
        check=True, capture_output=True,
    )
    return ca.read_text(encoding="utf-8")


def _make_tls_bundle(tmpdir):
    """Create an ephemeral EC CA + SAN leaf cert using an OpenSSL config file (LibreSSL + OpenSSL 3.x compatible)."""
    td = pathlib.Path(tmpdir)
    ca_key, ca_crt = td / "ca.key", td / "ca.crt"
    srv_key, srv_csr, srv_crt = td / "srv.key", td / "srv.csr", td / "srv.crt"
    ca_cfg = td / "ca.cnf"
    srv_cfg = td / "srv.cnf"
    ca_cfg.write_text(
        "[req]\ndistinguished_name=dn\nx509_extensions=v3_ca\nprompt=no\n"
        "[dn]\nCN=fixture-cluster-ca\n"
        "[v3_ca]\nbasicConstraints=critical,CA:TRUE\n"
        "keyUsage=critical,keyCertSign,cRLSign\n"
        "subjectKeyIdentifier=hash\n"
        "authorityKeyIdentifier=keyid:always\n",
        encoding="utf-8",
    )
    srv_cfg.write_text(
        "[v3_srv]\nbasicConstraints=critical,CA:FALSE\n"
        "keyUsage=critical,digitalSignature\n"
        "extendedKeyUsage=serverAuth\n"
        "subjectKeyIdentifier=hash\n"
        "authorityKeyIdentifier=keyid,issuer\n"
        "subjectAltName=DNS:connect.streams.example.invalid,DNS:alpha.streams.example.invalid,"
        "DNS:alpha.apps.example.invalid,DNS:keycloak.zentrale.svc.cluster.local\n",
        encoding="utf-8",
    )
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
         "-nodes", "-keyout", str(ca_key), "-out", str(ca_crt), "-days", "1", "-config", str(ca_cfg)],
        check=True, capture_output=True,
    )
    subprocess.run(
        ["openssl", "req", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
         "-nodes", "-keyout", str(srv_key), "-out", str(srv_csr), "-subj", "/CN=alpha.apps.example.invalid"],
        check=True, capture_output=True,
    )
    subprocess.run(
        ["openssl", "x509", "-req", "-in", str(srv_csr), "-CA", str(ca_crt), "-CAkey", str(ca_key),
         "-CAcreateserial", "-out", str(srv_crt), "-days", "1", "-extfile", str(srv_cfg), "-extensions", "v3_srv"],
        check=True, capture_output=True,
    )
    return str(ca_crt), str(srv_crt), str(srv_key), ca_crt.read_text(encoding="utf-8")


class _MockTerminalCluster:
    """In-process loopback TLS HTTP + RFC 6455 WebSocket server exercising real Net/PinnedHTTPS/WSClient offline."""

    def __init__(self, cert_path, key_path, ca_pem, *, entry_port=443,
                 allow_spoof=False, bypass_apps_login_to_broker_401=False,
                 allow_csrf_post=False, allow_outsider_app_session=False,
                 allow_ws_missing_origin=False, allow_ws_bad_origin=False,
                 mute_pty=False, allow_other_user_session=False, stale_reset_slot=False,
                 leak_terminal_secret=False):
        self.ca_b64 = base64.b64encode(ca_pem.encode("utf-8")).decode("ascii")
        self.entry_port = entry_port
        self.allow_spoof = allow_spoof
        self.bypass_apps_login_to_broker_401 = bypass_apps_login_to_broker_401
        self.allow_csrf_post = allow_csrf_post
        self.allow_outsider_app_session = allow_outsider_app_session
        self.allow_ws_missing_origin = allow_ws_missing_origin
        self.allow_ws_bad_origin = allow_ws_bad_origin
        self.mute_pty = mute_pty
        self.allow_other_user_session = allow_other_user_session
        self.stale_reset_slot = stale_reset_slot
        self.leak_terminal_secret = leak_terminal_secret
        self._lock = threading.Lock()
        self._codes = {}
        self._connect_sessions = {}
        self._app_sessions = {}
        self.sessions = {}
        self._slot_seq = 0
        self.ws_pongs_received = 0
        self._stop = threading.Event()
        self._ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self._ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        self._ctx.load_cert_chain(certfile=cert_path, keyfile=key_path)
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(64)
        self._sock.settimeout(0.2)
        self.port = self._sock.getsockname()[1]
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self._stop.set()
        try:
            self._sock.close()
        except OSError:
            pass
        self._thread.join(timeout=2.0)
        return False

    def _accept_loop(self):
        while not self._stop.is_set():
            try:
                raw, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._serve_conn, args=(raw,), daemon=True).start()

    def _read_http(self, conn):
        buf = bytearray()
        while b"\r\n\r\n" not in buf:
            chunk = conn.recv(4096)
            if not chunk:
                return None
            buf.extend(chunk)
        sep = buf.index(b"\r\n\r\n")
        head = bytes(buf[:sep]).decode("iso-8859-1").split("\r\n")
        leftover = bytes(buf[sep + 4:])
        parts = head[0].split(" ")
        method, target = parts[0], parts[1]
        headers = {}
        for line in head[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        clen = int(headers.get("content-length", "0"))
        body = bytearray(leftover)
        while len(body) < clen:
            chunk = conn.recv(clen - len(body))
            if not chunk:
                break
            body.extend(chunk)
        return method, target, headers, bytes(body[:clen]), bytes(body[clen:])

    def _send_http(self, conn, status, body=b"", *, content_type="application/json", extra_headers=()):
        reason = {
            200: "OK", 201: "Created", 302: "Found", 400: "Bad Request",
            401: "Unauthorized", 403: "Forbidden", 404: "Not Found",
        }.get(status, "OK")
        if isinstance(body, str):
            body = body.encode("utf-8")
        lines = [
            f"HTTP/1.1 {status} {reason}",
            f"Content-Type: {content_type}",
            f"Content-Length: {len(body)}",
            "Cache-Control: no-store",
            "Connection: close",
            *extra_headers,
        ]
        conn.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("iso-8859-1") + body)

    def _cookie(self, headers, name):
        raw = headers.get("cookie", "")
        if not raw:
            return None
        jar = SimpleCookie()
        jar.load(raw)
        m = jar.get(name)
        return m.value if m else None

    def _port_suffix(self):
        return "" if self.entry_port == 443 else f":{self.entry_port}"

    def _check_origin(self, headers, expected_origin, *, require_origin=False):
        orig = headers.get("origin", "")
        if orig:
            return orig == expected_origin
        if require_origin:
            return False
        return headers.get("x-requested-with", "").lower() == "nexus-terminal-workbench"

    def _serve_conn(self, raw):
        conn = None
        try:
            conn = self._ctx.wrap_socket(raw, server_side=True)
            conn.settimeout(5.0)
            req = self._read_http(conn)
            if req is None:
                return
            method, target, headers, body, extra = req
            host_hdr = headers.get("host", "").lower()
            host = host_hdr.split(":", 1)[0]
            split = urllib.parse.urlsplit(target)
            path, q = split.path, dict(urllib.parse.parse_qsl(split.query))
            issuer = "https://keycloak.zentrale.svc.cluster.local:8443/realms/example"
            ps = self._port_suffix()

            if host == "connect.streams.example.invalid":
                self._handle_connect(conn, method, path, q, headers, issuer, ps)
            elif host == "keycloak.zentrale.svc.cluster.local":
                self._handle_keycloak(conn, method, path, q, body, issuer)
            elif host == "alpha.streams.example.invalid":
                self._handle_stream_api(conn, path, headers)
            elif host == "alpha.apps.example.invalid":
                self._handle_apps(conn, method, path, q, headers, body, extra, issuer, ps)
            else:
                self._send_http(conn, 404, '{"error":"unknown host"}')
        except (OSError, ssl.SSLError):
            pass
        finally:
            if conn is not None:
                try:
                    conn.close()
                except OSError:
                    pass
            else:
                try:
                    raw.close()
                except OSError:
                    pass

    def _handle_connect(self, conn, method, path, q, headers, issuer, ps):
        if path == "/":
            sess = self._cookie(headers, "__Host-ws_connect")
            if not sess or sess not in self._connect_sessions:
                redir = urllib.parse.quote(f"https://connect.streams.example.invalid{ps}/oauth2/callback", safe="")
                loc = (f"{issuer}/protocol/openid-connect/auth?client_id=workspace-connect&response_type=code"
                       f"&state=st-con&nonce=n1&code_challenge=ch1&code_challenge_method=S256&redirect_uri={redir}")
                self._send_http(conn, 302, b"", extra_headers=[
                    "Set-Cookie: __Host-ws_connect_csrf=ok; Path=/; Secure; HttpOnly",
                    f"Location: {loc}",
                ])
                return
            who = self._connect_sessions[sess]
            if who == "member-a":
                html = '<article class="stream-card" data-stream="alpha"><a href="/kubeconfig/alpha">k</a></article>'
            else:
                html = "<h3>No accessible Streams</h3>"
            self._send_http(conn, 200, html, content_type="text/html; charset=utf-8")
            return
        if path == "/oauth2/callback":
            with self._lock:
                who = self._codes[q["code"]]["user"]
                sid = f"csess-{who}"
                self._connect_sessions[sid] = who
            self._send_http(conn, 302, b"", extra_headers=[
                f"Set-Cookie: __Host-ws_connect={sid}; Path=/; Secure; HttpOnly",
                "Location: /",
            ])
            return
        if path == "/kubeconfig/alpha":
            sess = self._cookie(headers, "__Host-ws_connect")
            if self._connect_sessions.get(sess) != "member-a":
                self._send_http(conn, 404, "not found", content_type="text/plain")
                return
            kcfg = (
                "apiVersion: v1\nkind: Config\nclusters:\n  - name: alpha\n    cluster:\n"
                f"      server: https://alpha.streams.example.invalid{ps}\n"
                "      tls-server-name: alpha.streams.example.invalid\n"
                f"      certificate-authority-data: {self.ca_b64}\n"
                "users:\n  - name: u\n    user:\n      exec:\n        args:\n"
                f"          - --oidc-issuer-url={issuer}\n"
                "          - --oidc-client-id=stream-alpha-login\n"
                "          - --oidc-pkce-method=S256\n"
            )
            self._send_http(conn, 200, kcfg, content_type="application/yaml", extra_headers=[
                'Content-Disposition: attachment; filename="alpha.yaml"',
            ])
            return
        self._send_http(conn, 404, "not found", content_type="text/plain")

    def _handle_keycloak(self, conn, method, path, q, body, issuer):
        if path == "/realms/example/protocol/openid-connect/auth":
            with self._lock:
                code = f"code-{len(self._codes) + 1}"
                self._codes[code] = {
                    "client_id": q["client_id"],
                    "redirect_uri": q["redirect_uri"],
                    "state": q["state"],
                }
            html = (
                f'<form id="kc-form-login" method="post" action="{issuer}/login-actions/authenticate?c={code}">'
                '<input name="username"><input type="password" name="password">'
                '<input type="hidden" name="credentialId" value=""></form>'
            )
            self._send_http(conn, 200, html, content_type="text/html; charset=utf-8")
            return
        if path == "/realms/example/login-actions/authenticate":
            form = dict(urllib.parse.parse_qsl(body.decode("utf-8")))
            with self._lock:
                info = self._codes[q["c"]]
                info["user"] = form["username"]
            loc = f"{info['redirect_uri']}?state={info['state']}&code={q['c']}&iss={urllib.parse.quote(issuer, safe='')}"
            self._send_http(conn, 302, b"", extra_headers=[f"Location: {loc}"])
            return
        if path == "/realms/example/protocol/openid-connect/token":
            form = dict(urllib.parse.parse_qsl(body.decode("utf-8")))
            with self._lock:
                who = self._codes[form["code"]]["user"]
            groups = ["/example-factory/alpha/admin"] if who in ("member-a", "peer-a") else ["/example-factory/beta/admin"]
            idt = _jwt({
                "iss": issuer, "aud": ["stream-alpha"], "groups": groups,
                "preferred_username": who, "human": True, "iat": 100, "exp": 1000,
            })
            self._send_http(conn, 200, json.dumps({"id_token": idt}))
            return
        self._send_http(conn, 404, '{"error":"unknown keycloak path"}')

    def _handle_stream_api(self, conn, path, headers):
        auth = headers.get("authorization", "")
        tok = auth[7:] if auth.startswith("Bearer ") else ""
        c = person_check.claims(tok)
        is_member = "/example-factory/alpha/admin" in c.get("groups", [])
        if path == "/version":
            self._send_http(conn, 200, json.dumps({"gitVersion": "v1.36.0"}))
            return
        if path == "/api/v1/namespaces":
            if is_member:
                self._send_http(conn, 200, json.dumps({"items": [{"metadata": {"name": "default"}}]}))
            else:
                self._send_http(conn, 403, '{"status":"Failure"}')
            return
        self._send_http(conn, 404, '{"status":"NotFound"}')

    def _handle_apps(self, conn, method, path, q, headers, body, extra, issuer, ps):
        app_origin = f"https://alpha.apps.example.invalid{ps}"
        if path == "/oauth2/callback":
            with self._lock:
                info = self._codes[q["code"]]
                who = info["user"]
            allowed_users = ("member-a", "peer-a", "outsider-a") if self.allow_outsider_app_session else ("member-a", "peer-a")
            if who not in allowed_users:
                self._send_http(conn, 403, '{"error":"forbidden"}')
                return
            with self._lock:
                sid = f"asess-{who}"
                self._app_sessions[sid] = who
            target = info.get("next_path", "/")
            self._send_http(conn, 302, b"", extra_headers=[
                f"Set-Cookie: __Host-ws_app={sid}; Path=/; Secure; HttpOnly",
                f"Location: {target}",
            ])
            return

        sess_cookie = self._cookie(headers, "__Host-ws_app")
        user = self._app_sessions.get(sess_cookie) if sess_cookie else None
        if user is None and self.allow_spoof and headers.get("x-forwarded-user"):
            user = headers["x-forwarded-user"]
        if user is None:
            # Planted R1-H1 fault: simulate X-Forwarded-Uri bypassing apps-login so terminal-broker answers 401.
            if self.bypass_apps_login_to_broker_401 and path.startswith("/terminal/api/") and headers.get("x-forwarded-uri"):
                self._send_http(conn, 401, '{"error":"missing apps-login verified X-Forwarded-User header"}')
                return
            accept = headers.get("accept", "")
            if "text/html" in accept and not path.startswith("/terminal/ws/"):
                redir = urllib.parse.quote(f"{app_origin}/oauth2/callback", safe="")
                with self._lock:
                    st_id = f"st-app-{len(self._codes) + 1}"
                loc = (f"{issuer}/protocol/openid-connect/auth?client_id=stream-alpha-apps&response_type=code"
                       f"&state={st_id}&nonce=n2&code_challenge=ch2&code_challenge_method=S256&redirect_uri={redir}")
                self._send_http(conn, 302, b"", extra_headers=[
                    "Set-Cookie: __Host-ws_app_csrf=ok; Path=/; Secure; HttpOnly",
                    f"Location: {loc}",
                ])
                return
            self._send_http(conn, 401, '{"error":"unauthorized"}')
            return

        # Authenticated echo app at /
        if path == "/" and method == "GET":
            echo = {
                "path": "/", "user": user, "groups": "/example-factory/alpha/admin",
                "headers": ["Host", "X-Forwarded-Access-Token", "X-Forwarded-User", "X-Forwarded-Email",
                            "X-Forwarded-Groups", "X-Forwarded-Preferred-Username"],
                "token": {"present": True, "azp": "stream-alpha-apps", "aud": ["account"], "human": True, "lifetime": 900},
            }
            self._send_http(conn, 200, json.dumps(echo))
            return

        # Terminal UI root
        if path == "/terminal/" and method == "GET":
            # Include real UI documentation text mentioning Authorization: Bearer to verify zero false positives.
            html = ("<!DOCTYPE html><html><body><h1>Nexus Terminal Workbench</h1>"
                    "<li>Transmitted via <code>Authorization: Bearer</code> header on attach.</li></body></html>")
            self._send_http(conn, 200, html, content_type="text/html; charset=utf-8")
            return

        # Terminal WebSocket PTY endpoint: /terminal/ws/sessions/<sid>
        if path.startswith("/terminal/ws/sessions/") and method == "GET":
            sid = path[len("/terminal/ws/sessions/"):]
            orig = headers.get("origin", "")
            if not orig and not self.allow_ws_missing_origin:
                self._send_http(conn, 403, '{"error":"same-origin Origin header required"}')
                return
            if orig and orig != app_origin and not self.allow_ws_bad_origin:
                self._send_http(conn, 403, '{"error":"cross-origin request refused"}')
                return
            with self._lock:
                rec = self.sessions.get(sid)
            if rec is None or (rec["owner"] != user and not self.allow_other_user_session):
                self._send_http(conn, 404, '{"error":"session not found"}')
                return
            self._run_mock_ws(conn, headers, extra, rec)
            return

        # CSRF check on state-changing REST routes
        if method in ("POST", "DELETE"):
            if not self.allow_csrf_post and not self._check_origin(headers, app_origin, require_origin=False):
                self._send_http(conn, 403, '{"error":"cross-origin or missing Origin/X-Requested-With"}')
                return

        if path == "/terminal/api/sessions" and method == "POST":
            with self._lock:
                self._slot_seq += 1
                sid = f"tui-a1b2c3d4{self._slot_seq:04x}"
                slot = f"slot-{self._slot_seq}"
                rec = {"session_id": sid, "slot_id": slot, "owner": user, "reset_count": 0}
                self.sessions[sid] = rec
            payload = dict(rec)
            if self.leak_terminal_secret:
                payload["access_token"] = "leaked-secret-value"
            self._send_http(conn, 201, json.dumps(payload))
            return

        if path.startswith("/terminal/api/sessions/"):
            rest = path[len("/terminal/api/sessions/"):].split("/")
            sid, action = rest[0], (rest[1] if len(rest) == 2 else None)
            with self._lock:
                rec = self.sessions.get(sid)
            if rec is None or (rec["owner"] != user and not self.allow_other_user_session):
                self._send_http(conn, 404, '{"error":"session not found"}')
                return
            if action is None and method == "GET":
                self._send_http(conn, 200, json.dumps(rec))
                return
            if action is None and method == "DELETE":
                with self._lock:
                    self.sessions.pop(sid, None)
                self._send_http(conn, 200, json.dumps({"deleted": True, "session_id": sid}))
                return
            if action == "reset" and method == "POST":
                with self._lock:
                    prev = rec["slot_id"]
                    if not self.stale_reset_slot:
                        self._slot_seq += 1
                        rec["slot_id"] = f"slot-{self._slot_seq}"
                    rec["reset_count"] += 1
                    resp = {**rec, "previous_slot_id": prev, "reset_latency_ms": 12.0}
                self._send_http(conn, 200, json.dumps(resp))
                return

        self._send_http(conn, 404, '{"error":"not found"}')

    def _ws_read_client_frame(self, conn, buf):
        def read_exact(n):
            while len(buf) < n:
                c = conn.recv(4096)
                if not c:
                    return None
                buf.extend(c)
            out = bytes(buf[:n])
            del buf[:n]
            return out

        hdr = read_exact(2)
        if hdr is None:
            return None
        b0, b1 = hdr[0], hdr[1]
        op = b0 & 0x0F
        masked = bool(b1 & 0x80)
        length = b1 & 0x7F
        if length == 126:
            (length,) = struct.unpack("!H", read_exact(2))
        elif length == 127:
            (length,) = struct.unpack("!Q", read_exact(8))
        mask_key = read_exact(4) if masked else None
        payload = read_exact(length) if length else b""
        if mask_key:
            payload = person_check.ws_mask(payload, mask_key)
        return op, payload

    def _run_mock_ws(self, conn, headers, extra, rec):
        ws_key = headers.get("sec-websocket-key", "")
        accept = person_check.ws_accept_key(ws_key)
        resp = (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept}\r\n"
            "Cache-Control: no-store\r\n\r\n"
        )
        conn.sendall(resp.encode("ascii"))
        # Send a PING before ready to verify WSClient auto-handles RFC 6455 control frames.
        conn.sendall(person_check.ws_encode_frame(person_check.WS_OP_PING, b"hb", masked=False))
        ready = json.dumps({"type": "ready", "session_id": rec["session_id"], "slot_id": rec["slot_id"]}).encode("utf-8")
        conn.sendall(person_check.ws_encode_frame(person_check.WS_OP_TEXT, ready, masked=False))
        buf = bytearray(extra)
        while True:
            frame = self._ws_read_client_frame(conn, buf)
            if frame is None:
                return
            op, payload = frame
            if op == person_check.WS_OP_PONG:
                with self._lock:
                    self.ws_pongs_received += 1
                continue
            if op == person_check.WS_OP_CLOSE:
                conn.sendall(person_check.ws_encode_frame(person_check.WS_OP_CLOSE, struct.pack("!H", 1000), masked=False))
                return
            if op == person_check.WS_OP_BINARY and not self.mute_pty:
                text = payload.decode("utf-8", "replace")
                m = re.search(r"printf\s+'%s%s\\n'\s+(\S+)\s+(\S+)", text)
                if m:
                    out = (m.group(1) + m.group(2) + "\n").encode("utf-8")
                    conn.sendall(person_check.ws_encode_frame(person_check.WS_OP_BINARY, out, masked=False))


class FakeNet:
    """In-memory HTTPS stub exercising Walk without live network calls and recording all HTTP methods."""

    def __init__(self, ca_pem, *, lead_manage_membership=False, lead_manage_members=None,
                 outsider_ns_status=403, leak_kubeconfig_secret=False, member_groups=None):
        self.ca_b64 = base64.b64encode(ca_pem.encode("utf-8")).decode("ascii")
        self.lead_manage_membership = lead_manage_membership
        self.lead_manage_members = lead_manage_members
        self.outsider_ns_status = outsider_ns_status
        self.leak_kubeconfig_secret = leak_kubeconfig_secret
        self.member_groups = member_groups if member_groups is not None else ["/example-factory/alpha/admin"]
        self.calls = []
        self._codes = {}
        self._sessions = {}

    def _hdrs(self, pairs=()):
        h = http.client.HTTPMessage()
        for k, v in pairs:
            h[k] = v
        return h

    def call(self, url, method="GET", *, jar=None, form=None, bearer=None, ctx=None, accept=None, raw=None):
        self.calls.append((method, url))
        parts = urllib.parse.urlsplit(url)
        q = dict(urllib.parse.parse_qsl(parts.query))
        issuer = "https://keycloak.zentrale.svc.cluster.local:8443/realms/example"
        admin_base = "https://keycloak.zentrale.svc.cluster.local:8443/admin/realms/example"

        # 1. Connect page entry + callback + kubeconfig
        if parts.hostname == "connect.streams.example.invalid":
            if parts.path == "/":
                sess = next((c.value for c in (jar or []) if c.name == "__Host-ws_connect"), None)
                if not sess:
                    h = self._hdrs([
                        ("Set-Cookie", "__Host-ws_connect_csrf=ok; Path=/; Secure; HttpOnly"),
                        ("Location", f"{issuer}/protocol/openid-connect/auth?client_id=workspace-connect&response_type=code"
                                     f"&state=st1&code_challenge=ch1&code_challenge_method=S256"
                                     f"&redirect_uri={urllib.parse.quote('https://connect.streams.example.invalid/oauth2/callback', safe='')}"),
                    ])
                    self._extract(jar, url, h)
                    return 302, h, ""
                who = self._sessions[sess]
                if who == "member-a":
                    return 200, self._hdrs(), '<article class="stream-card" data-stream="alpha"><a href="/kubeconfig/alpha">k</a></article>'
                return 200, self._hdrs(), "<h3>No accessible Streams</h3>"
            if parts.path == "/oauth2/callback":
                who = self._codes[q["code"]]["user"]
                sid = f"sess-{who}"
                self._sessions[sid] = who
                h = self._hdrs([
                    ("Set-Cookie", f"__Host-ws_connect={sid}; Path=/; Secure; HttpOnly"),
                    ("Location", "/"),
                ])
                self._extract(jar, url, h)
                return 302, h, ""
            if parts.path == "/kubeconfig/alpha":
                sess = next((c.value for c in (jar or []) if c.name == "__Host-ws_connect"), None)
                who = self._sessions.get(sess)
                if who != "member-a":
                    return 404, self._hdrs(), "not found"
                extra = "# eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ4In0.c2ln\n" if self.leak_kubeconfig_secret else ""
                body = (
                    "apiVersion: v1\nkind: Config\nclusters:\n  - name: alpha\n    cluster:\n"
                    "      server: https://alpha.streams.example.invalid\n"
                    "      tls-server-name: alpha.streams.example.invalid\n"
                    f"      certificate-authority-data: {self.ca_b64}\n"
                    "users:\n  - name: u\n    user:\n      exec:\n        args:\n"
                    f"          - --oidc-issuer-url={issuer}\n"
                    "          - --oidc-client-id=stream-alpha-login\n"
                    "          - --oidc-pkce-method=S256\n" + extra
                )
                return 200, self._hdrs([("Content-Disposition", 'attachment; filename="alpha.yaml"')]), body

        # 2. Keycloak OIDC auth/login/token + Admin console & REST API
        if parts.hostname == "keycloak.zentrale.svc.cluster.local":
            if parts.path == "/admin/example/console/":
                return 200, self._hdrs(), "<html>console</html>"
            if parts.path == "/admin/example/console/whoami":
                return 200, self._hdrs(), json.dumps({"realm_access": []})
            if parts.path == "/realms/example/protocol/openid-connect/auth":
                code = f"code-{len(self._codes) + 1}"
                self._codes[code] = {
                    "client_id": q["client_id"],
                    "redirect_uri": q["redirect_uri"],
                    "state": q["state"],
                    "response_mode": q.get("response_mode", "query"),
                }
                form_html = (
                    f'<form id="kc-form-login" method="post" action="{issuer}/login-actions/authenticate?c={code}">'
                    '<input name="username"><input type="password" name="password">'
                    '<input type="hidden" name="credentialId" value=""></form>'
                )
                return 200, self._hdrs(), form_html
            if parts.path == "/realms/example/login-actions/authenticate":
                code = q["c"]
                info = self._codes[code]
                info["user"] = form["username"]
                sep = "#" if info["response_mode"] == "fragment" else "?"
                loc = f"{info['redirect_uri']}{sep}state={info['state']}&code={code}&iss={urllib.parse.quote(issuer, safe='')}"
                return 302, self._hdrs([("Location", loc)]), ""
            if parts.path == "/realms/example/protocol/openid-connect/token":
                info = self._codes[form["code"]]
                who = info["user"]
                if form["client_id"] == "security-admin-console":
                    at = _jwt({
                        "typ": "Bearer", "iss": issuer, "azp": "security-admin-console",
                        "aud": [admin_base], "scope": "openid kc-admin-api",
                        "resource_access": {"realm-management": {"roles": ["query-groups"]}},
                        "iat": 100, "exp": 1000, "sid": "s1", "sub": "lead-sub",
                    })
                    return 200, self._hdrs(), json.dumps({"access_token": at, "access_token_type": "Bearer"})
                groups = self.member_groups if who == "member-a" else ["/example-factory/beta/admin"]
                idt = _jwt({
                    "iss": issuer, "aud": ["stream-alpha"], "groups": groups,
                    "preferred_username": who, "human": True, "iat": 100, "exp": 1000,
                })
                return 200, self._hdrs(), json.dumps({"id_token": idt})
            if parts.path.startswith("/admin/realms/example"):
                sub = parts.path.removeprefix("/admin/realms/example")
                if sub == "/groups":
                    return 200, self._hdrs(), json.dumps([{"id": "fac-1", "name": "example-factory"}])
                if sub == "/groups/fac-1/children":
                    return 200, self._hdrs(), json.dumps([{"id": "st-alpha", "name": "alpha"}])
                if sub == "/groups/st-alpha/children":
                    return 200, self._hdrs(), json.dumps([
                        {"id": "g-admin", "name": "admin"},
                        {"id": "g-gitops", "name": "gitops"},
                        {"id": "g-lead", "name": "lead"},
                    ])
                if sub == "/groups/g-admin/members":
                    return 200, self._hdrs(), json.dumps([{"id": "u-member", "username": "member-a"}])
                if sub == "/groups/g-gitops/members":
                    return 200, self._hdrs(), json.dumps([])
                if sub == "/groups/g-lead/members":
                    return 200, self._hdrs(), json.dumps([{"id": "u-lead", "username": "lead-a"}])
                if sub in ("/groups/g-admin", "/groups/g-gitops", "/groups/g-lead"):
                    access = {"view": True, "viewMembers": True, "manage": False, "manageMembership": self.lead_manage_membership}
                    if self.lead_manage_members is not None:
                        access["manageMembers"] = self.lead_manage_members
                    return 200, self._hdrs(), json.dumps({"id": sub.rsplit("/", 1)[1], "access": access})
                if sub.startswith("/group-by-path/example-factory/beta"):
                    return 403, self._hdrs(), '{"error":"forbidden"}'
                if sub in ("/groups/fac-1/members", "/users"):
                    return 403, self._hdrs(), '{"error":"forbidden"}'
                return 403, self._hdrs(), '{"error":"unexpected admin path"}'

        # 3. Stream virtual API
        if parts.hostname == "alpha.streams.example.invalid":
            c = person_check.claims(bearer)
            is_member = any(g == "/example-factory/alpha/admin" for g in c.get("groups", []))
            if parts.path == "/version":
                return 200, self._hdrs(), json.dumps({"gitVersion": "v1.34.0"})
            if parts.path == "/api/v1/namespaces":
                if is_member or self.outsider_ns_status == 200:
                    return 200, self._hdrs(), json.dumps({"items": [{"metadata": {"name": "default"}}]})
                return self.outsider_ns_status, self._hdrs(), '{"status":"Failure"}'

        raise AssertionError(f"unexpected FakeNet request: {method} {url}")

    def _extract(self, jar, url, hdrs):
        if jar is None:
            return
        req = urllib.request.Request(url)

        class _Resp:
            def info(self):
                return hdrs

        jar.extract_cookies(_Resp(), req)


class PersonCheckTest(unittest.TestCase):
    def test_selftest_passes_all_checks(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = person_check.main(["--selftest"])
        self.assertEqual(rc, 0)
        self.assertEqual(buf.getvalue().strip(), "ok selftest: 84 checks")

    def test_missing_required_flags_refused(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as ctx:
            person_check.parse_args([])
        self.assertEqual(ctx.exception.code, 2)

    def test_lead_requires_factory_and_other_stream(self):
        base = [
            "--entry", "127.0.0.1:9443",
            "--domain", "streams.example.invalid",
            "--identity-url", "https://keycloak.zentrale.svc.cluster.local:8443",
            "--realm", "example",
            "--ca", "/dev/null",
            "--stream", "alpha",
            "--member", "member-a",
            "--outsider", "outsider-a",
            "--lead", "lead-a",
        ]
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
            person_check.parse_args(base)
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("--factory", err.getvalue())
        self.assertIn("--other-stream", err.getvalue())

    def test_apply_refuses_unfilled_registry_placeholder(self):
        with tempfile.TemporaryDirectory() as td:
            man = pathlib.Path(td) / "app.yaml"
            man.write_text("apiVersion: v1\nkind: Namespace\nmetadata:\n  name: web\n# <registry>\n", encoding="utf-8")
            base = [
                "--entry", "127.0.0.1:9443",
                "--domain", "streams.example.invalid",
                "--identity-url", "https://keycloak.zentrale.svc.cluster.local:8443",
                "--realm", "example",
                "--ca", "/dev/null",
                "--stream", "alpha",
                "--member", "member-a",
                "--outsider", "outsider-a",
                "--apply", str(man),
            ]
            err = io.StringIO()
            with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
                person_check.parse_args(base)
            self.assertEqual(ctx.exception.code, 2)
            self.assertIn("<registry>", err.getvalue())

    def test_valid_arguments_and_app_manifest_parse_cleanly(self):
        app_path = HERE / "person_check_app.yaml"
        self.assertTrue(app_path.is_file())
        with tempfile.TemporaryDirectory() as td:
            filled = pathlib.Path(td) / "filled.yaml"
            filled.write_text(
                app_path.read_text(encoding="utf-8").replace(
                    "<registry>", "999988887777.dkr.ecr.eu-central-1.amazonaws.com/example"
                ),
                encoding="utf-8",
            )
            parsed = person_check.parse_args([
                "--entry", "127.0.0.1:9443",
                "--domain", "streams.example.invalid",
                "--identity-url", "https://keycloak.zentrale.svc.cluster.local:8443",
                "--realm", "example",
                "--ca", "/dev/null",
                "--stream", "alpha",
                "--member", "member-a",
                "--outsider", "outsider-a",
                "--lead", "lead-a",
                "--factory", "example-factory",
                "--other-stream", "beta",
                "--app-domain", "apps.example.invalid",
                "--apply", str(filled),
            ])
        self.assertEqual(parsed.connect_host, "connect.streams.example.invalid")
        self.assertIsNone(parsed.stream_ca_pem)
        self.assertEqual(len(parsed.apply_docs), 3)

    def _run_walk(self, net, extra_args=()):
        argv = [
            "--entry", "127.0.0.1:9443",
            "--domain", "streams.example.invalid",
            "--identity-url", "https://keycloak.zentrale.svc.cluster.local:8443",
            "--realm", "example",
            "--ca", "/dev/null",
            "--stream", "alpha",
            "--member", "member-a",
            "--outsider", "outsider-a",
            *extra_args,
        ]
        args = person_check.parse_args(argv)
        old_env = {k: os.environ.get(k) for k in ("PERSON_CHECK_MEMBER_PASSWORD", "PERSON_CHECK_OUTSIDER_PASSWORD", "PERSON_CHECK_LEAD_PASSWORD")}
        os.environ.update({
            "PERSON_CHECK_MEMBER_PASSWORD": "pw-m",
            "PERSON_CHECK_OUTSIDER_PASSWORD": "pw-o",
            "PERSON_CHECK_LEAD_PASSWORD": "pw-l",
        })
        buf = io.StringIO()
        try:
            w = person_check.Walk(args, net)
            with contextlib.redirect_stdout(buf):
                w.person("member", args.member, args.member_password_env, "member")
                w.person("outsider", args.outsider, args.outsider_password_env, "outsider")
                if args.lead:
                    w.person("lead", args.lead, args.lead_password_env, "lead")
        finally:
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        return w.ok, buf.getvalue()

    def test_walk_happy_path_is_strictly_read_only_against_keycloak_and_logs_skips(self):
        with tempfile.TemporaryDirectory() as td:
            net = FakeNet(_make_ca_pem(td))
            ok, out = self._run_walk(net, ("--lead", "lead-a", "--factory", "example-factory", "--other-stream", "beta"))
        self.assertTrue(ok, out)
        self.assertIn("ok lead/read-only-access:", out)
        self.assertIn("SKIP member/apply-manifest:", out)
        self.assertIn("SKIP member/app-steps:", out)
        self.assertIn("SKIP lead/other-group-id:", out)
        # M8: zero mutating calls (PUT/DELETE/PATCH/POST) against Keycloak /admin/ API.
        kc_admin_methods = [m for m, u in net.calls if "/admin/realms/" in u]
        self.assertTrue(kc_admin_methods)
        self.assertTrue(all(m == "GET" for m in kc_admin_methods), kc_admin_methods)

    def test_walk_planted_failures_are_caught(self):
        with tempfile.TemporaryDirectory() as td:
            ca = _make_ca_pem(td)
            # 1) Lead has manageMembership=true -> read-only-access fails closed.
            ok, out = self._run_walk(
                FakeNet(ca, lead_manage_membership=True),
                ("--lead", "lead-a", "--factory", "example-factory", "--other-stream", "beta"),
            )
            self.assertFalse(ok)
            self.assertIn("FAIL lead/read-only-access:", out)
            # 2) Outsider gets HTTP 200 on virtual namespaces -> api-namespaces fails closed.
            ok, out = self._run_walk(FakeNet(ca, outsider_ns_status=200))
            self.assertFalse(ok)
            self.assertIn("FAIL outsider/api-namespaces:", out)
            # 3) Static token leaked in kubeconfig -> no-secret fails closed.
            ok, out = self._run_walk(FakeNet(ca, leak_kubeconfig_secret=True))
            self.assertFalse(ok)
            self.assertIn("FAIL member/no-secret:", out)
            # 4) Group whose factory name matches stream name ("/alpha/other/admin") must not match stream "alpha".
            ok, out = self._run_walk(FakeNet(ca, member_groups=["/alpha/other/admin"]))
            self.assertFalse(ok)
            self.assertIn("FAIL member/stream-token:", out)

            # 5) Lead with non-false manageMembers (e.g. "yes" or True) fails closed.
            ok, out = self._run_walk(
                FakeNet(ca, lead_manage_members="unknown"),
                ("--lead", "lead-a", "--factory", "example-factory", "--other-stream", "beta"),
            )
            self.assertFalse(ok)
            self.assertIn("FAIL lead/read-only-access:", out)

    def test_app_received_detects_custom_group_claim_and_rejects_unanchored_group_paths(self):
        seen = {
            "path": "/", "user": "u", "groups": "/f/alpha/admin",
            "headers": ["Host", "X-Forwarded-Access-Token", "X-Forwarded-User", "X-Forwarded-Email", "X-Forwarded-Groups"],
            "token": {"present": True, "azp": "stream-alpha-apps", "aud": ["account"], "human": True,
                      "claims": ["azp", "aud", "human", "custom_groups"], "lifetime": 900},
        }
        res = person_check.app_received(seen, "alpha", "stream-alpha-apps", ["admin"], group_claim="custom_groups")
        self.assertIn("no group in the access token", res["missing"])

        # SF4: Anchored regex rejects nested decoy paths like /extra/f/alpha/admin.
        nested_seen = {
            **seen,
            "groups": "/extra/f/alpha/admin",
            "token": {"present": True, "azp": "stream-alpha-apps", "aud": ["account"], "human": True, "lifetime": 900},
        }
        nested_res = person_check.app_received(nested_seen, "alpha", "stream-alpha-apps", ["admin"])
        self.assertTrue(any("X-Forwarded-Groups" in m for m in nested_res["missing"]), nested_res["missing"])

    def test_terminal_cli_flag_validation(self):
        base = [
            "--entry", "127.0.0.1:9443",
            "--domain", "streams.example.invalid",
            "--identity-url", "https://keycloak.zentrale.svc.cluster.local:8443",
            "--realm", "example",
            "--ca", "/dev/null",
            "--stream", "alpha",
            "--member", "member-a",
            "--outsider", "outsider-a",
        ]
        # Default OFF leaves terminal_path None.
        parsed_default = person_check.parse_args(base)
        self.assertIsNone(parsed_default.terminal_path)
        self.assertFalse(parsed_default.terminal_only)

        bad_cases = (
            (["--terminal-path", "/terminal/"], "--app-domain"),
            (["--terminal-only"], "--terminal-path"),
            (["--terminal-peer", "peer-a"], "--terminal-path"),
            (["--app-domain", "apps.example.invalid", "--terminal-path", "/"], "--terminal-path"),
            (["--app-domain", "apps.example.invalid", "--terminal-path", "/terminal"], "--terminal-path"),
            (["--app-domain", "apps.example.invalid", "--terminal-path", "/oauth2/term/"], "--terminal-path"),
        )
        for extra, expect_msg in bad_cases:
            with self.subTest(extra=extra):
                err = io.StringIO()
                with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
                    person_check.parse_args(base + extra)
                self.assertEqual(ctx.exception.code, 2)
                self.assertIn(expect_msg, err.getvalue())

        parsed = person_check.parse_args(base + [
            "--app-domain", "apps.example.invalid",
            "--terminal-path", "/terminal/",
            "--terminal-only",
            "--terminal-peer", "peer-a",
        ])
        self.assertEqual(parsed.terminal_path, "/terminal/")
        self.assertTrue(parsed.terminal_only)
        self.assertEqual(parsed.terminal_peer, "peer-a")

    def _run_terminal_main(self, *, entry_port=443, extra_args=(), **server_kw):
        with tempfile.TemporaryDirectory() as td:
            ca_path, cert_path, key_path, ca_pem = _make_tls_bundle(td)
            with _MockTerminalCluster(cert_path, key_path, ca_pem, entry_port=entry_port, **server_kw) as srv:
                argv = [
                    "--entry", f"127.0.0.1:{srv.port}",
                    "--entry-port", str(entry_port),
                    "--domain", "streams.example.invalid",
                    "--identity-url", "https://keycloak.zentrale.svc.cluster.local:8443",
                    "--realm", "example",
                    "--resolve", f"keycloak.zentrale.svc.cluster.local=127.0.0.1:{srv.port}",
                    "--ca", ca_path,
                    "--stream", "alpha",
                    "--member", "member-a",
                    "--outsider", "outsider-a",
                    "--app-domain", "apps.example.invalid",
                    "--terminal-path", "/terminal/",
                    "--timeout", "2",
                    *extra_args,
                ]
                env_keys = (
                    "PERSON_CHECK_MEMBER_PASSWORD",
                    "PERSON_CHECK_OUTSIDER_PASSWORD",
                    "PERSON_CHECK_TERMINAL_PEER_PASSWORD",
                )
                old_env = {k: os.environ.get(k) for k in env_keys}
                os.environ.update({
                    "PERSON_CHECK_MEMBER_PASSWORD": "SecretMemberPass!99",
                    "PERSON_CHECK_OUTSIDER_PASSWORD": "SecretOutsiderPass!88",
                    "PERSON_CHECK_TERMINAL_PEER_PASSWORD": "SecretPeerPass!77",
                })
                buf = io.StringIO()
                try:
                    with contextlib.redirect_stdout(buf):
                        rc = person_check.main(argv)
                finally:
                    for k, v in old_env.items():
                        if v is None:
                            os.environ.pop(k, None)
                        else:
                            os.environ[k] = v
                return rc, buf.getvalue(), dict(srv.sessions), srv.ws_pongs_received

    def test_terminal_probe_happy_path_combined_and_terminal_only_with_zero_leaks(self):
        # 1) Combined mode (echo app + terminal probe + second authenticated peer user on default port 443)
        rc, out, leftover, pongs = self._run_terminal_main(
            entry_port=443, extra_args=("--terminal-peer", "peer-a")
        )
        self.assertEqual(rc, 0, out)
        self.assertEqual(leftover, {}, "finally: cleanup must leave zero active sessions")
        self.assertGreaterEqual(pongs, 2, "WSClient must answer RFC 6455 PING frames on initial and post-reset WS")
        for step in (
            "ok member/app-request:",
            "ok member/terminal-unauth:",
            "ok member/terminal-ui:",
            "ok member/terminal-session:",
            "ok member/terminal-ws-origin:",
            "ok member/terminal-ws-pty:",
            "ok member/terminal-isolation:",
            "ok member/terminal-reset:",
            "ok member/terminal-cleanup:",
            "ok member/terminal-no-secret:",
            "ok all steps",
        ):
            self.assertIn(step, out)
        self.assertIn("outsider refused at apps-login", out)
        self.assertIn("peer refused at broker (GET=404 reset=404 DELETE=404 WS=404)", out)
        # Zero secrets, passwords, cookies, or tokens printed anywhere in stdout
        # (exclude member/no-secret's own legend listing SECRET_PATTERNS key names).
        non_legend_out = "\n".join(line for line in out.splitlines() if not line.startswith("ok member/no-secret:"))
        hits, _ = person_check.secret_hits(non_legend_out)
        self.assertEqual(sum(hits.values()), 0, hits)
        for secret in ("SecretMemberPass!99", "SecretOutsiderPass!88", "SecretPeerPass!77", "asess-", "csess-", "eyJ"):
            self.assertNotIn(secret, out)

        # 2) --terminal-only mode on non-443 --entry-port 9443 (verifies explicit port in Origin & Host)
        rc2, out2, leftover2, pongs2 = self._run_terminal_main(
            entry_port=9443, extra_args=("--terminal-only",)
        )
        self.assertEqual(rc2, 0, out2)
        self.assertEqual(leftover2, {})
        self.assertGreaterEqual(pongs2, 2)
        self.assertIn("SKIP member/app-steps: --terminal-only set", out2)
        self.assertIn("ok member/terminal-auth:", out2)
        self.assertIn("ok member/terminal-cleanup:", out2)

    def test_terminal_probe_planted_failures_fail_closed_and_still_cleanup(self):
        cases = (
            ("allow_spoof", {"allow_spoof": True}, "FAIL member/terminal-unauth:", False),
            ("spoof_bypass_broker_401", {"bypass_apps_login_to_broker_401": True}, "FAIL member/terminal-unauth:", False),
            ("broken_csrf_post", {"allow_csrf_post": True}, "FAIL member/terminal-session:", True),
            ("outsider_gets_apps_session", {"allow_outsider_app_session": True}, "FAIL member/terminal-isolation:", True),
            ("ws_missing_origin", {"allow_ws_missing_origin": True}, "FAIL member/terminal-ws-origin:", True),
            ("ws_bad_origin", {"allow_ws_bad_origin": True}, "FAIL member/terminal-ws-origin:", True),
            ("mute_pty", {"mute_pty": True}, "FAIL member/terminal-ws-pty:", True),
            ("other_user_access", {"allow_other_user_session": True}, "FAIL member/terminal-isolation:", True),
            ("stale_reset_slot", {"stale_reset_slot": True}, "FAIL member/terminal-reset:", True),
            ("leaked_secret", {"leak_terminal_secret": True}, "FAIL member/terminal-no-secret:", True),
        )
        for name, kw, want_fail, expect_cleanup in cases:
            with self.subTest(case=name):
                extra = ("--terminal-only", "--terminal-peer", "peer-a") if name == "other_user_access" else ("--terminal-only",)
                rc, out, leftover, _ = self._run_terminal_main(extra_args=extra, **kw)
                self.assertEqual(rc, 1, out)
                self.assertIn(want_fail, out)
                self.assertEqual(leftover, {}, f"case {name} leaked a terminal session")
                if expect_cleanup:
                    self.assertIn("ok member/terminal-cleanup:", out)
                # terminal-no-secret runs in finally: even when earlier steps fail.
                if name != "leaked_secret":
                    self.assertIn("ok member/terminal-no-secret:", out)


if __name__ == "__main__":
    unittest.main()
