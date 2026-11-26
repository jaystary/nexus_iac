#!/usr/bin/env python3
"""Offline self-test, input-validation, and planted-failure walk tests for tools/ausrollen/person_check.py (Issue #111)."""

import base64
import contextlib
import http.client
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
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
    def test_selftest_passes_all_69_checks(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = person_check.main(["--selftest"])
        self.assertEqual(rc, 0)
        self.assertEqual(buf.getvalue().strip(), "ok selftest: 69 checks")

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


if __name__ == "__main__":
    unittest.main()
