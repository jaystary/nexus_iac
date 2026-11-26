#!/usr/bin/env python3
"""Synthetic person login check for a Stream and its application through the entry gateway (Issue #111).

Walks synthetic persons through the people path of an installation with plain HTTPS calls the way a browser and
kubelogin walk it: a member of the Stream's access group, an outsider in no group of the Stream, and optionally a
lead only in the Stream's lead group reading its Stream's members through Keycloak's admin console login.

Writes nothing declared (when --apply is passed, the member exercises server-side apply of a test workload manifest
inside its own virtual Stream API only). Every installation, Stream, person, and host comes from flags or environment
variables. Never prints a password, cookie, authorization code, or token; prints claims and status facts only.
Standard library only.

Usage:
    python3 -I tools/ausrollen/person_check.py --help
    python3 -I tools/ausrollen/person_check.py --selftest
"""

import argparse
import base64
import hashlib
import http.client
import http.cookiejar
import json
import os
import re
import secrets
import socket
import ssl
import sys
import time
import urllib.parse
import urllib.request
from html.parser import HTMLParser

BODY_LIMIT = 4 * 1024 * 1024
# Browser Accept header: oauth2-proxy answers JSON-only callers with 401 instead of a login redirect.
BROWSER_ACCEPT = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"


class Fail(Exception):
    pass


class Refused(Fail):
    """The Stream refused what a member applied: a finding, printed in full; the run stops."""


# --- pure helpers (covered by --selftest) -------------------------------------------------------------------------


def b64url(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def pkce(verifier=None):
    """RFC 7636 S256: (verifier, challenge)."""
    verifier = verifier or secrets.token_urlsafe(48)
    return verifier, b64url(hashlib.sha256(verifier.encode()).digest())


def origin(url):
    """(scheme, host, port) with the default port filled in."""
    p = urllib.parse.urlsplit(url)
    return p.scheme, (p.hostname or "").lower(), p.port or {"https": 443, "http": 80}.get(p.scheme)


def show(url):
    """An address without query or fragment: safe to print (the query may carry a code or state)."""
    p = urllib.parse.urlsplit(url)
    return f"{p.scheme}://{p.netloc}{p.path or '/'}"


def expect_redirect(status, location, base, want_url):
    """A redirect to exactly the origin and path of want_url; returns (absolute url, query dict)."""
    if status not in (301, 302, 303, 307, 308):
        raise Fail(f"expected a redirect to {show(want_url)}, came HTTP {status}")
    if not location:
        raise Fail(f"expected a redirect to {show(want_url)}, came HTTP {status} without Location")
    url = urllib.parse.urljoin(base, location)
    got, want = urllib.parse.urlsplit(url), urllib.parse.urlsplit(want_url)
    if origin(url) != origin(want_url) or (got.path or "/") != (want.path or "/"):
        raise Fail(f"expected a redirect to {show(want_url)}, came one to {show(url)}")
    q = dict(urllib.parse.parse_qsl(got.query, keep_blank_values=True))
    # Support response_mode=fragment used by keycloak-js for the admin console login.
    q.update(urllib.parse.parse_qsl(got.fragment, keep_blank_values=True))
    return url, q


# What must never appear in a served connect page or kubeconfig body; CA certificates are expected.
SECRET_PATTERNS = {
    "jwt": r"eyJ[A-Za-z0-9_-]{6,}\.eyJ[A-Za-z0-9_-]{6,}\.?[A-Za-z0-9_-]*",
    "private-key": r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----",
    "client-secret": r"(?i)client[-_]secret",
    "id-token": r"(?i)id[-_]token",
    "refresh-token": r"(?i)refresh[-_]token",
    "access-token": r"(?i)access[-_]token",
    "kubeconfig-credential": r"(?im)^\s*(?:token|tokenFile|client-key-data|client-key|client-certificate-data|password|username|auth-provider)\s*:",
    "authorization": r"(?i)\bauthorization\s*[:=]|\bbearer\s+[A-Za-z0-9._~+/-]{8,}",
}


def secret_hits(text):
    """Pattern name -> count of hits in text and in every base64 value it embeds; plus the number of CERTIFICATE blocks."""
    blobs = [text]
    for b in re.findall(r"(?:-data:\s*|-data=)([A-Za-z0-9+/=]{16,})", text):
        try:
            blobs.append(base64.b64decode(b, validate=True).decode("utf-8", "replace"))
        except ValueError:
            pass
    hits = {name: sum(len(re.findall(rx, blob)) for blob in blobs) for name, rx in SECRET_PATTERNS.items()}
    return hits, sum(blob.count("-----BEGIN CERTIFICATE-----") for blob in blobs[1:])


def answer(hdrs, body):
    """A server's refusal, printable: WWW-Authenticate and the start of the body, with anything JWT-shaped masked."""
    masked = re.sub(SECRET_PATTERNS["jwt"], "<jwt>", " ".join(body.split()))[:200]
    return f"WWW-Authenticate={hdrs.get('WWW-Authenticate')!r} body={masked!r}"


def token_facts(c, issuer):
    """The checkable shape of an access token's claims; no value that grants anything."""
    return (f"typ={c.get('typ')} iss={c.get('iss')} iss-matches={'yes' if c.get('iss') == issuer else 'no'} aud={c.get('aud')} "
            f"azp={c.get('azp')} scope={c.get('scope')!r} sid={'present' if c.get('sid') else 'absent'} "
            f"sub={'present' if c.get('sub') else 'absent'} lifetime={c.get('exp', 0) - c.get('iat', 0)}s claims={sorted(c)}")


def admin_entry_missing(c, admin_api):
    """What a token lacks for Keycloak 26.8.2's admin REST API: audience <base>/admin/realms/<realm> and scope kc-admin-api."""
    miss = []
    if "kc-admin-api" not in (c.get("scope") or "").split():
        miss.append("scope kc-admin-api")
    if admin_api not in as_list(c.get("aud")):
        miss.append(f"aud {admin_api}")
    return miss


def app_received(seen, stream, client, roles, group_claim="groups"):
    """Verify what the echo application received behind the Stream login proxy: forwarded user headers and app access token."""
    hdr = {h.lower() for h in seen.get("headers") or []}
    tok = seen.get("token") or {}
    groups = [g for g in (seen.get("groups") or "").split(",") if g]
    role_pat = re.compile(rf"^/[^/]+/{re.escape(stream)}/(?:{'|'.join(re.escape(r) for r in roles)})$") if roles else None
    mine = [g for g in groups if role_pat and role_pat.fullmatch(g)]
    # oauth2-proxy sets a header only for a claim it has; the login client's basic scope may give no preferred_username.
    miss = [f"header {h}" for h in ("x-forwarded-access-token", "x-forwarded-user", "x-forwarded-email", "x-forwarded-groups") if h not in hdr]
    if not tok.get("present"):
        miss.append("an access token in X-Forwarded-Access-Token")
    if tok.get("azp") != client:
        miss.append(f"azp {client}, came {tok.get('azp')}")
    if f"stream-{stream}" in as_list(tok.get("aud")):
        miss.append(f"no aud stream-{stream}, came {tok.get('aud')}")
    if tok.get("human") is not True:
        miss.append("human true")
    if tok.get(group_claim) or group_claim in (tok.get("claims") or []):
        miss.append("no group in the access token")
    if not mine:
        miss.append(f"a group /…/{stream}/<one of {roles}> in X-Forwarded-Groups, came {groups}")
    groups_in_tok = bool(tok.get(group_claim) or group_claim in (tok.get("claims") or []))
    facts = (f"token present azp={tok.get('azp')} aud={tok.get('aud')} human={tok.get('human')} lifetime={tok.get('lifetime')}s "
             f"groups-in-token={'yes' if groups_in_tok else 'no'}; user={'present' if seen.get('user') else 'absent'} "
             f"X-Forwarded-Groups={groups} X-Forwarded-Preferred-Username={'present' if 'x-forwarded-preferred-username' in hdr else 'absent'}")
    return {"missing": miss, "facts": facts}


def app_browser_hits(responses):
    """Anything a browser received on the application host that is a token, a key, or a cookie other than the proxy's."""
    hits = []
    for url, hdrs, body in responses:
        for name, value in (hdrs.items() if hasattr(hdrs, "items") else []):
            if name.lower() == "set-cookie" and not value.lstrip().startswith("__Host-ws_app"):
                hits.append(f"cookie {value.split('=', 1)[0].strip()} from {show(url)}")
            elif re.search(SECRET_PATTERNS["jwt"], value):
                hits.append(f"JWT in header {name} from {show(url)}")
        for label in ("jwt", "private-key"):
            if re.search(SECRET_PATTERNS[label], body):
                hits.append(f"{label} in the body from {show(url)}")
    return hits


ACCOUNT = re.compile(r"(?<![0-9])[0-9]{12}(?![0-9])")


def mask(text):
    """Mask 12-digit AWS account numbers in printed server messages (a refusal may quote a registry image)."""
    return ACCOUNT.sub("<acct>", text)


def split_docs(text):
    """The documents of a multi-document YAML file, in order; empty and comment-only documents dropped."""
    docs, cur = [], []
    for line in text.split("\n"):
        if re.match(r"^---(\s|$)", line):
            docs.append(cur)
            cur = []
        elif line.rstrip() != "...":
            cur.append(line)
    docs.append(cur)
    return ["\n".join(d).strip("\n") + "\n" for d in docs if any(x.strip() and not x.lstrip().startswith("#") for x in d)]


def _scalar(v):
    v = re.sub(r"\s+#.*$", "", v).strip()
    return v[1:-1] if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"" else v


def doc_head(doc):
    """apiVersion, kind, metadata.name and metadata.namespace of one document, block or one-line flow style.
    shortcut: reads only these four plain scalars (no anchors, no multi-line flow maps); enough for a probe manifest."""
    top, meta, lines = {}, {}, doc.split("\n")
    for i, line in enumerate(lines):
        m = re.match(r"^([A-Za-z]+):(.*)$", line)
        if not m:
            continue
        key, rest = m.group(1), _scalar(m.group(2)) if not m.group(2).strip().startswith("{") else m.group(2).strip()
        if key != "metadata":
            top[key] = rest
        elif rest.startswith("{"):
            body = rest[1:rest.rfind("}")]
            # Strip nested maps and lists (labels, annotations) before reading top-level metadata scalars.
            while re.search(r"[{\[][^{}\[\]]*[}\]]", body):
                body = re.sub(r"[{\[][^{}\[\]]*[}\]]", "", body)
            for part in body.split(","):
                k, _, v = part.partition(":")
                meta[k.strip()] = _scalar(v)
        else:
            indent = None
            for sub in lines[i + 1:]:
                if not sub.strip() or sub.lstrip().startswith("#"):
                    continue
                w = len(sub) - len(sub.lstrip(" "))
                if w == 0:
                    break
                indent = indent or w
                if w == indent:
                    k, _, v = sub.strip().partition(":")
                    meta[k] = _scalar(v)
    return {"apiVersion": top.get("apiVersion"), "kind": top.get("kind"), "name": meta.get("name") or None, "namespace": meta.get("namespace") or None}


def group_path(api_version):
    return f"/api/{api_version}" if "/" not in api_version else f"/apis/{api_version}"


def resource_path(head, discovery):
    """The object's URL path from its API group version's discovery document (an APIResourceList)."""
    q = lambda v: urllib.parse.quote(v, safe="")
    for r in discovery.get("resources", []):
        if r.get("kind") == head["kind"] and "/" not in r.get("name", ""):
            if not r.get("namespaced"):
                return f"{group_path(head['apiVersion'])}/{r['name']}/{q(head['name'])}"
            if not head["namespace"]:
                raise Fail(f"expected metadata.namespace for the namespaced {head['kind']} {head['name']}")
            return f"{group_path(head['apiVersion'])}/namespaces/{q(head['namespace'])}/{r['name']}/{q(head['name'])}"
    raise Fail(f"expected kind {head['kind']} in the discovery of {head['apiVersion']}, the Stream's API does not serve it")


def refusal(status, body):
    """Who refused a write (admission, rbac, other) and the API's Status in full: code, reason, message, details."""
    try:
        s = json.loads(body)
    except ValueError:
        s = None
    if not isinstance(s, dict) or s.get("kind") != "Status":
        return "other", mask(f"HTTP {status} body={body[:2000]!r}")
    msg = s.get("message", "")
    by = ("admission" if re.search(r"admission webhook|ValidatingAdmissionPolicy|denied (the )?request|violates PodSecurity", msg)
          else "rbac" if status == 403 and " cannot " in msg else "other")
    details = f" details={json.dumps(s['details'], sort_keys=True)}" if s.get("details") else ""
    return by, mask(f"HTTP {status} reason={s.get('reason')} message={msg!r}{details}")


def outcome(before, status, after):
    """kubectl's words for one server-side apply: before is 'absent', the old resourceVersion, or None if unreadable."""
    if status == 201 or before == "absent":
        return "created"
    if before is None:
        return "configured or unchanged (not readable before the apply)"
    return "unchanged" if before == after else "configured"


def deploy_state(d):
    """(available, facts, replica failure) of a Deployment object."""
    spec, st, meta = d.get("spec", {}), d.get("status", {}), d.get("metadata", {})
    want = spec.get("replicas", 1)
    conds = {c.get("type"): c for c in st.get("conditions", [])}
    ok = (st.get("observedGeneration", 0) >= meta.get("generation", 1) and conds.get("Available", {}).get("status") == "True"
          and st.get("availableReplicas", 0) >= want and st.get("updatedReplicas", 0) >= want)
    facts = (f"replicas want={want} updated={st.get('updatedReplicas', 0)} ready={st.get('readyReplicas', 0)} available={st.get('availableReplicas', 0)}; "
             + ("; ".join(f"{c.get('type')}={c.get('status')} {c.get('reason', '')}: {c.get('message', '')}" for c in st.get("conditions", [])) or "no conditions"))
    return ok, mask(facts), conds.get("ReplicaFailure", {}).get("status") == "True"


def pod_waits(pods):
    """Why a namespace's pods do not run: waiting or terminated containers, else failed pod conditions."""
    out = []
    for p in pods.get("items", []):
        name, st = p.get("metadata", {}).get("name"), p.get("status", {})
        cs = st.get("initContainerStatuses", []) + st.get("containerStatuses", [])
        for c in cs:
            w = c.get("state", {}).get("waiting") or c.get("state", {}).get("terminated")
            if w:
                out.append(f"{name}/{c.get('name')} {w.get('reason')}: {w.get('message', '')}")
        if not cs:
            out += [f"{name} {c.get('type')}={c.get('status')} {c.get('reason')}: {c.get('message')}" for c in st.get("conditions", []) if c.get("status") == "False"]
    return mask("; ".join(out)) if out else f"{len(pods.get('items', []))} pods, none reports a waiting container"


def named(items, name):
    """The one entry of an admin API group list with this name, or None."""
    found = [g for g in items if isinstance(g, dict) and g.get("name") == name]
    return found[0] if len(found) == 1 else None


class _Forms(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.forms, self._cur = [], None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form":
            self._cur = {"id": a.get("id") or "", "action": a.get("action") or "", "method": (a.get("method") or "get").lower(), "inputs": {}, "password": False}
            self.forms.append(self._cur)
        elif tag == "input" and self._cur is not None:
            if (a.get("type") or "").lower() == "password":
                self._cur["password"] = True
            if a.get("name") and (a.get("type") or "").lower() == "hidden":
                self._cur["inputs"][a["name"]] = a.get("value") or ""

    def handle_endtag(self, tag):
        if tag == "form":
            self._cur = None


def login_form(page):
    """Keycloak's login form (id kc-form-login, else the first form with a password field): (action, hidden inputs)."""
    p = _Forms()
    p.feed(page)
    forms = [f for f in p.forms if f["id"] == "kc-form-login"] or [f for f in p.forms if f["password"]]
    if not forms or not forms[0]["action"] or forms[0]["method"] != "post":
        return None
    return forms[0]["action"], forms[0]["inputs"]


def page_feedback(page):
    """The message Keycloak shows on a refused or interrupted login, for a FAIL line."""
    m = re.search(r'(?:id="input-error[^"]*"|class="[^"]*(?:kc-feedback-text|pf-m-danger|alert-error)[^"]*")[^>]*>\s*([^<]{1,200})', page)
    t = re.search(r"<title>\s*([^<]{1,120})", page)
    return (m.group(1).strip() if m else "") or (t.group(1).strip() if t else "no message")


def page_streams(page):
    """Streams a connect page lists (stream card data-stream attributes)."""
    return sorted(set(re.findall(r'<article[^>]*class="[^"]*stream-card[^"]*"[^>]*data-stream="([^"]+)"', page)))


def parse_kubeconfig(text):
    """Extract checkable fields from the kubeconfig served by the connect page."""
    def one(rx):
        m = re.search(rx, text, re.M)
        return m.group(1) if m else None
    return {
        "server": one(r"^\s*server:\s*(\S+)"),
        "tlsServerName": one(r"^\s*tls-server-name:\s*(\S+)"),
        "ca": one(r"^\s*certificate-authority-data:\s*(\S+)"),
        "issuer": one(r"--oidc-issuer-url=(\S+)"),
        "client": one(r"--oidc-client-id=(\S+)"),
        "pkce": "--oidc-pkce-method=S256" in text,
        "noSecret": not re.search(r"^\s*(token|client-key-data|client-certificate-data|password):", text, re.M),
    }


def claims(jwt):
    seg = jwt.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(seg + "=" * (-len(seg) % 4)))


def as_list(v):
    return v if isinstance(v, list) else ([] if v is None else [v])


def parse_addr(text):
    host, _, port = text.rpartition(":")
    if not host or not port.isdigit():
        raise ValueError(f"expected <ip>:<port>, got {text!r}")
    return host.strip("[]"), int(port)


def parse_resolve(items):
    out = {}
    for item in items:
        host, sep, addr = item.partition("=")
        if not sep or not host:
            raise ValueError(f"expected <host>=<ip>:<port>, got {item!r}")
        out[host.lower()] = parse_addr(addr)
    return out


# --- network -----------------------------------------------------------------------------------------------------


class PinnedHTTPS(http.client.HTTPSConnection):
    """TLS to a chosen local address with the real host name as SNI, certificate name, and Host header."""

    def __init__(self, host, port, addr, **kw):
        super().__init__(host, port, **kw)
        self._addr = addr

    def connect(self):
        sock = socket.create_connection(self._addr, self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


class Net:
    def __init__(self, routes, ctx, timeout):
        self.routes, self.ctx, self.timeout = routes, ctx, timeout

    def call(self, url, method="GET", form=None, jar=None, bearer=None, ctx=None, accept=BROWSER_ACCEPT, json_body=None, raw=None):
        """One request, redirects not followed: (status, headers, body text). raw = (content type, bytes)."""
        p = urllib.parse.urlsplit(url)
        if p.scheme != "https":
            raise Fail(f"refusing to call {show(url)}: not https")
        host, port = p.hostname.lower(), p.port or 443
        conn = PinnedHTTPS(p.hostname, port, self.routes.get(host, (host, port)), context=ctx or self.ctx, timeout=self.timeout)
        headers = {"Accept": accept, "User-Agent": "person-check/1"}
        req = urllib.request.Request(url, method=method)
        if jar is not None:
            jar.add_cookie_header(req)
            if req.unredirected_hdrs.get("Cookie"):
                headers["Cookie"] = req.unredirected_hdrs["Cookie"]
        if bearer:
            headers["Authorization"] = "Bearer " + bearer
        body = None
        if form is not None:
            body = urllib.parse.urlencode(form).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        elif json_body is not None:
            body = json.dumps(json_body).encode()
            headers["Content-Type"] = "application/json"
        elif raw is not None:
            headers["Content-Type"], body = raw
        try:
            conn.request(method, (p.path or "/") + (f"?{p.query}" if p.query else ""), body=body, headers=headers)
            resp = conn.getresponse()
            raw_bytes = resp.read(BODY_LIMIT)
        except (OSError, http.client.HTTPException) as e:
            raise Fail(f"{method} {show(url)}: {type(e).__name__}: {e}")
        finally:
            conn.close()
        if jar is not None:
            jar.extract_cookies(resp, req)
        return resp.status, resp.headers, raw_bytes.decode("utf-8", "replace")


# --- the walk ----------------------------------------------------------------------------------------------------


class Walk:
    def __init__(self, a, net):
        self.a, self.net, self.ok = a, net, True
        self.issuer = f"{a.identity_url.rstrip('/')}/realms/{a.realm}"
        port = "" if a.entry_port == 443 else f":{a.entry_port}"
        self.connect = f"https://{a.connect_host}{port}"
        self.stream_host = f"{a.stream}.{a.domain}"
        self.stream_server = f"https://{self.stream_host}{port}"
        self.stream_ca = None
        self.stopped = False

    def step(self, who, name, fn):
        try:
            facts = fn()
        except Fail as e:
            print(f"FAIL {who}/{name}: {e}", flush=True)
            self.ok = False
            self.stopped = self.stopped or isinstance(e, Refused)
            return None
        print(f"ok {who}/{name}: {facts[0]}", flush=True)
        return facts[1] if len(facts) > 1 else True

    def sign_in(self, auth_url, jar, user, password, want_redirect):
        """GET the authorization URL; post the login form if Keycloak shows one; verify the redirect back."""
        status, hdrs, page = self.net.call(auth_url, jar=jar)
        form_seen = False
        if status == 200:
            form = login_form(page)
            if not form:
                raise Fail(f"expected the login form or a redirect, came HTTP 200 without a login form ({page_feedback(page)})")
            action, fields = form
            action = urllib.parse.urljoin(auth_url, action)
            if origin(action) != origin(self.issuer):
                raise Fail(f"expected the form to post to {show(self.issuer)}, it posts to {show(action)}")
            fields.update({"username": user, "password": password})
            fields.setdefault("credentialId", "")
            status, hdrs, page = self.net.call(action, "POST", form=fields, jar=jar)
            form_seen = True
            if status == 200:
                raise Fail(f"expected a redirect to {show(want_redirect)} after the password, came HTTP 200 ({page_feedback(page)})")
        url, q = expect_redirect(status, hdrs.get("Location"), auth_url, want_redirect)
        return url, q, form_seen

    def person(self, who, user, pw_env, kind):
        a = self.a
        member = kind == "member"
        password = os.environ.get(pw_env or "", "")
        if not password:
            print(f"FAIL {who}/input: expected the password in ${pw_env}, the variable is empty or unset", flush=True)
            self.ok = False
            return
        jar = http.cookiejar.CookieJar()
        st = {}
        callback = f"{self.connect}/oauth2/callback"

        def connect_start():
            status, hdrs, _ = self.net.call(f"{self.connect}/", jar=jar)
            if status in (302, 303) and urllib.parse.urlsplit(urllib.parse.urljoin(self.connect, hdrs.get("Location") or "")).path == "/oauth2/start":
                url, _ = expect_redirect(status, hdrs.get("Location"), f"{self.connect}/", f"{self.connect}/oauth2/start")
                status, hdrs, _ = self.net.call(url, jar=jar)
            url, q = expect_redirect(status, hdrs.get("Location"), f"{self.connect}/", f"{self.issuer}/protocol/openid-connect/auth")
            miss = [k for k in ("client_id", "state", "code_challenge", "redirect_uri") if not q.get(k)]
            if miss or q.get("code_challenge_method") != "S256" or q.get("response_type") != "code":
                raise Fail(f"expected code flow with state and PKCE S256, missing {miss or 'S256/code'}")
            if q["redirect_uri"] != callback:
                raise Fail(f"expected redirect_uri {callback}, came {q['redirect_uri']}")
            if a.connect_client and q["client_id"] != a.connect_client:
                raise Fail(f"expected client_id {a.connect_client}, came {q['client_id']}")
            if not any(c.name.startswith("__Host-ws_connect") for c in jar):
                raise Fail("expected a __Host-ws_connect* CSRF cookie from oauth2-proxy, none came")
            st["auth"], st["state"] = url, q["state"]
            return (f"302 to {show(url)} client_id={q['client_id']} state=present pkce=S256 nonce={'present' if q.get('nonce') else 'absent'} scope={q.get('scope', '')!r}",)

        def login():
            url, q, form_seen = self.sign_in(st["auth"], jar, user, password, callback)
            if q.get("state") != st["state"] or not q.get("code"):
                raise Fail("expected the callback with the same state and a code, came " + ("another state" if q.get("state") != st["state"] else "no code"))
            if q.get("iss") and q["iss"] != self.issuer:
                raise Fail(f"expected iss={self.issuer}, came {q['iss']}")
            st["callback"] = url
            return (f"login form {'posted' if form_seen else 'skipped (session)'}, 302 to {show(url)} with code, state matches",)

        def session():
            status, hdrs, _ = self.net.call(st["callback"], jar=jar)
            expect_redirect(status, hdrs.get("Location"), st["callback"], f"{self.connect}/")
            if not any(c.name.startswith("__Host-ws_connect") and not c.name.endswith("_csrf") for c in jar):
                raise Fail("expected the session cookie __Host-ws_connect after the callback, none came")
            return ("callback 302 to / with session cookie __Host-ws_connect",)

        def page():
            status, hdrs, body = self.net.call(f"{self.connect}/", jar=jar)
            if status != 200:
                raise Fail(f"expected 200 for the connect page with a session, came HTTP {status}")
            listed = page_streams(body)
            link = f'href="/kubeconfig/{a.stream}"' in body
            cmd = f"kubectl --kubeconfig ./nexus-{a.stream}.kubeconfig get namespaces" in body
            if member and (a.stream not in listed or not link):
                raise Fail(f"expected the page to list Stream {a.stream} with its kubeconfig link, it lists {listed or 'none'}")
            # The connect page admits only access groups (admin/gitops); a lead-only person sees no Stream card.
            if not member and a.stream in listed:
                raise Fail(f"expected the page not to list Stream {a.stream} for a person outside its access group, it does")
            st["page_body"] = body
            group_link = f"/admin/{a.realm}/console/#/{a.realm}/groups" in body
            return (f"200 streams={listed or 'none'} kubeconfig-link={'yes' if link else 'no'} connect-command={'yes' if cmd else 'no'} "
                    f"group-link={'yes' if group_link else 'no'} cache-control={hdrs.get('Cache-Control')!r}",)

        def kubeconfig():
            status, hdrs, body = self.net.call(f"{self.connect}/kubeconfig/{a.stream}", jar=jar)
            if not member:
                if status != 404:
                    raise Fail(f"expected 404 for the kubeconfig of a person outside the access group, came HTTP {status}")
                return ("404 as the specification says for a person outside the Stream's access group",)
            if status != 200:
                raise Fail(f"expected 200 with the kubeconfig, came HTTP {status}")
            st["kubeconfig_body"] = body
            k = parse_kubeconfig(body)
            want = {"server": self.stream_server, "tlsServerName": self.stream_host, "issuer": self.issuer, "client": f"stream-{a.stream}-login"}
            bad = {f: (k[f], v) for f, v in want.items() if k[f] != v}
            if bad or not k["pkce"] or not k["noSecret"] or not k["ca"] or "attachment" not in (hdrs.get("Content-Disposition") or ""):
                raise Fail(f"expected kubeconfig {want} with PKCE S256, a CA, no secret, as attachment; differs: {bad or 'pkce/ca/secret/attachment'}")
            try:
                self.stream_ca = base64.b64decode(k["ca"]).decode()
            except ValueError:
                raise Fail("expected base64 certificate-authority-data, it does not decode")
            st["client"] = k["client"]
            return (f"200 attachment server={k['server']} tls-server-name={k['tlsServerName']} client={k['client']} pkce=S256 no-secret ca=present",)

        def token():
            client = st.get("client") or f"stream-{a.stream}-login"
            verifier, challenge = pkce()
            state = secrets.token_urlsafe(16)
            q = urllib.parse.urlencode({"client_id": client, "response_type": "code", "scope": "openid", "redirect_uri": a.login_redirect,
                                        "state": state, "nonce": secrets.token_urlsafe(16), "code_challenge": challenge, "code_challenge_method": "S256"})
            url, back, form_seen = self.sign_in(f"{self.issuer}/protocol/openid-connect/auth?{q}", jar, user, password, a.login_redirect)
            if back.get("state") != state or not back.get("code"):
                raise Fail("expected the redirect with the same state and a code, came " + (back.get("error") or "another state or no code"))
            status, _, body = self.net.call(f"{self.issuer}/protocol/openid-connect/token", "POST", accept="application/json", form={
                "grant_type": "authorization_code", "code": back["code"], "redirect_uri": a.login_redirect, "client_id": client, "code_verifier": verifier})
            try:
                id_token = json.loads(body)["id_token"] if status == 200 else None
            except (ValueError, KeyError):
                id_token = None
            if not id_token:
                raise Fail(f"expected 200 with an id_token from {client}, came HTTP {status}")
            c = claims(id_token)
            aud, groups = as_list(c.get("aud")), as_list(c.get(a.group_claim))
            grp_re = (
                re.compile(rf"^/{re.escape(a.factory)}/{re.escape(a.stream)}/[^/]+$")
                if a.factory
                else re.compile(rf"^/[^/]+/{re.escape(a.stream)}/[^/]+$")
            )
            mine = [g for g in groups if isinstance(g, str) and grp_re.fullmatch(g)]
            if f"stream-{a.stream}" not in aud:
                raise Fail(f"expected aud stream-{a.stream}, came {aud}")
            if member and not mine:
                raise Fail(f"expected a group of Stream {a.stream} in {a.group_claim}, came {groups}")
            if not member and mine:
                raise Fail(f"expected no group of Stream {a.stream} for an outsider, came {mine}")
            st["token"] = id_token
            return (f"client={client} code flow S256 (form {'posted' if form_seen else 'skipped, session'}) preferred_username={c.get('preferred_username', '<absent>')} "
                    f"{a.group_claim}={groups} aud={aud} human={c.get('human')} lifetime={c.get('exp', 0) - c.get('iat', 0)}s",)

        def stream_call(path, method="GET", raw=None):
            """Call the Stream's API through the entry with the person's Stream token (memory only)."""
            pem = self.stream_ca or a.stream_ca_pem
            if not pem:
                raise Fail("expected the Stream's CA from the member's kubeconfig or --stream-ca, have none")
            return self.net.call(f"{self.stream_server}{path}", method, bearer=st["token"], ctx=ssl.create_default_context(cadata=pem),
                                 accept="application/json", raw=raw)

        def jload(body, what):
            try:
                return json.loads(body)
            except ValueError:
                raise Fail(f"expected JSON from {what}, came something else")

        def api(path, want_status):
            def run():
                status, _, body = stream_call(path)
                if status != want_status:
                    raise Fail(f"expected HTTP {want_status} for GET {path}, came HTTP {status}")
                if status != 200:
                    return (f"{status} as the specification says for a person outside the Stream's groups",)
                try:
                    data = json.loads(body)
                except ValueError:
                    raise Fail(f"expected JSON from GET {path}, came something else")
                if path == "/version":
                    return (f"200 gitVersion={data.get('gitVersion')}",)
                names = sorted(i["metadata"]["name"] for i in data.get("items", []))
                return (f"200 namespaces={len(names)} {names}",)
            return run

        def no_secret():
            found, certs = {}, 0
            sizes = []
            for label in ("page_body", "kubeconfig_body"):
                hits, c = secret_hits(st[label])
                certs += c
                sizes.append(f"{label.split('_')[0]} {len(st[label])} bytes")
                for k, v in hits.items():
                    found[k] = found.get(k, 0) + v
            total = sum(found.values())
            searched = ", ".join(SECRET_PATTERNS)
            if total:
                raise Fail(f"expected 0 hits for {searched} in {' and '.join(sizes)} (with embedded base64 decoded), came {total}: "
                           + ", ".join(f"{k}={v}" for k, v in found.items() if v))
            return (f"searched {' and '.join(sizes)} (with embedded base64 decoded) for {searched}: 0 hits; CA certificate blocks={certs} (expected)",)

        def member_diagnose():
            at, c, _ = self.console_login(jar, user, password)
            url = f"{a.identity_url.rstrip('/')}/admin/realms/{a.realm}/groups?first=0&max=1&briefRepresentation=true"
            status, hdrs, body = self.net.call(url, bearer=at, accept="application/json")
            return (f"facts, not checks: own security-admin-console token {token_facts(c, self.issuer)}; "
                    f"missing for the admin API: {admin_entry_missing(c, url.split('/groups?')[0]) or 'nothing'}; "
                    f"GET /admin/realms/<realm>/groups HTTP {status}" + ("" if status == 200 else f" ({answer(hdrs, body)})"),)

        def apply_manifest():
            # Server-side apply inside the Stream's virtual API with the member's own token.
            discovery, refused, n = {}, [], 0
            for n, doc in enumerate(a.apply_docs, 1):
                h = doc_head(doc)
                gv = h["apiVersion"]
                if gv not in discovery:
                    status, _, body = stream_call(group_path(gv))
                    if status != 200:
                        raise Fail(f"expected 200 for the discovery of {gv}, came HTTP {status}")
                    discovery[gv] = jload(body, f"the discovery of {gv}")
                path = resource_path(h, discovery[gv])
                label = f"{h['kind']} {h['namespace'] + '/' if h['namespace'] and '/namespaces/' in path else ''}{h['name']}"
                status, _, body = stream_call(path)
                before = "absent" if status == 404 else jload(body, path)["metadata"].get("resourceVersion") if status == 200 else None
                status, hdrs, body = stream_call(path + "?fieldManager=person-check", "PATCH", raw=("application/apply-patch+yaml", doc.encode()))
                warn = "; ".join(hdrs.get_all("Warning") or [])
                if status not in (200, 201):
                    by, text = refusal(status, body)
                    refused.append((h, by))
                    print(f"FAIL {who}/apply-object: {label} refused by {by}: {text}", flush=True)
                    continue
                after = jload(body, path)["metadata"].get("resourceVersion")
                print(f"ok {who}/apply-object: {label} {outcome(before, status, after)}" + (f" warnings={mask(warn)!r}" if warn else ""), flush=True)
            if refused:
                note = ""
                if any(h["kind"] == "Namespace" for h, _ in refused):
                    review = {"apiVersion": "authorization.k8s.io/v1", "kind": "SelfSubjectAccessReview",
                              "spec": {"resourceAttributes": {"verb": "create", "resource": "namespaces"}}}
                    status, _, body = stream_call("/apis/authorization.k8s.io/v1/selfsubjectaccessreviews", "POST",
                                                  raw=("application/json", json.dumps(review).encode()))
                    r = jload(body, "the SelfSubjectAccessReview").get("status", {}) if status == 201 else {}
                    note = (f"; may this person create namespaces at all: SelfSubjectAccessReview HTTP {status} allowed={r.get('allowed')} "
                            f"denied={r.get('denied')} reason={mask(r.get('reason', ''))!r}")
                raise Refused(f"the Stream refused {len(refused)} of {n} objects (" + ", ".join(f"{h['kind']} {h['name']} by {by}" for h, by in refused)
                              + f"){note}: a finding, the run stops here")
            return (f"{n} objects of {a.apply} applied by server-side apply, field manager person-check",)

        def app_available():
            deps = [h for h in map(doc_head, a.apply_docs) if h["kind"] == "Deployment" and h["apiVersion"] == "apps/v1"]
            start, last, done = time.monotonic(), {}, []
            while deps:
                for h in list(deps):
                    path = f"/apis/apps/v1/namespaces/{h['namespace']}/deployments/{h['name']}"
                    status, _, body = stream_call(path)
                    if status != 200:
                        raise Fail(f"expected 200 for {path}, came HTTP {status}")
                    ok, facts, failure = deploy_state(jload(body, path))
                    if failure:
                        raise Refused(f"Deployment {h['namespace']}/{h['name']} cannot create its pods: {facts}: a finding, the run stops here")
                    last[h["name"]] = facts
                    if ok:
                        deps.remove(h)
                        done.append(f"Deployment {h['namespace']}/{h['name']} available after {int(time.monotonic() - start)}s ({facts})")
                if deps and time.monotonic() - start >= a.apply_wait:
                    h = deps[0]
                    status, _, body = stream_call(f"/api/v1/namespaces/{h['namespace']}/pods")
                    pods = pod_waits(jload(body, "the pods")) if status == 200 else f"pods HTTP {status}"
                    raise Fail(f"expected Deployment {h['namespace']}/{h['name']} available within {a.apply_wait}s, it is not: {last[h['name']]}; pods: {pods}")
                if deps:
                    time.sleep(5)
            return ("; ".join(done) or "no apps/v1 Deployment in the manifest, nothing to wait for",)

        steps = [("connect-start", connect_start), ("login", login), ("session", session), ("page", page), ("kubeconfig", kubeconfig)]
        if kind == "lead":
            steps += self.lead_steps(jar, user, password, st)
        else:
            steps += ([("no-secret", no_secret)] if member else []) + [
                ("stream-token", token), ("api-version", api("/version", 200)),
                ("api-namespaces", api("/api/v1/namespaces", 200 if member else 403))]
            if member and a.apply:
                steps += [("apply-manifest", apply_manifest), ("app-available", app_available)]
            elif member:
                print(f"SKIP {who}/apply-manifest: --apply not set", flush=True)
            if member and a.diagnose:
                steps.append(("diagnose", member_diagnose))
            if a.app_domain:
                steps += self.app_steps(jar, user, password, member)
            else:
                print(f"SKIP {who}/app-steps: --app-domain not set", flush=True)
        for name, fn in steps:
            if self.step(who, name, fn) is None:
                print(f"FAIL {who}/rest: not run, {name} failed", flush=True)
                return

    def lead_steps(self, jar, user, password, st):
        """Read-only FGAP v2 check for a Stream lead through Keycloak's built-in security-admin-console client."""
        a = self.a
        kc = a.identity_url.rstrip("/")
        console = f"{kc}/admin/{a.realm}/console/"
        api = f"{kc}/admin/realms/{a.realm}"
        roles = ("admin", "gitops", "lead")
        page = "first=0&max=100&briefRepresentation=true"

        def admin(path, method="GET"):
            status, hdrs, body = self.net.call(api + path, method, bearer=st["admin"], accept="application/json")
            st["diag"] = answer(hdrs, body)
            try:
                return status, (json.loads(body) if body.strip() else None)
            except ValueError:
                return status, None

        def came(status):
            return f"HTTP {status} ({st.get('diag', '')})"

        def console_token():
            at, c, form_seen = self.console_login(jar, user, password)
            rm = sorted(((c.get("resource_access") or {}).get("realm-management") or {}).get("roles") or [])
            # Keycloak 26.8.2 uses lightweight access tokens on security-admin-console; only query-groups is allowed.
            if rm not in ([], ["query-groups"]):
                raise Fail(f"expected realm-management roles [] or ['query-groups'], came {rm}")
            st["admin"], st["claims"] = at, c
            w_status, w_hdrs, w_body = self.net.call(f"{kc}/admin/{a.realm}/console/whoami?currentRealm={urllib.parse.quote(a.realm)}",
                                                     bearer=at, accept="application/json")
            try:
                w_roles = json.loads(w_body).get("realm_access") if w_status == 200 else None
            except (ValueError, AttributeError):
                w_roles = None
            return (f"console {show(console)} 200; client=security-admin-console code flow S256 (form {'posted' if form_seen else 'skipped, session'}) "
                    f"realm-management roles={rm}; {token_facts(c, self.issuer)}; whoami HTTP {w_status}"
                    + (f" realm_access={w_roles}" if w_status == 200 else f" ({answer(w_hdrs, w_body)})"),)

        def diagnose():
            out = []
            for label, url, accept in [("realm", api, "application/json"), ("groups/count", f"{api}/groups/count", "application/json"),
                                       (f"group-by-path/{a.factory}", f"{api}/group-by-path/{urllib.parse.quote(a.factory)}", "application/json"),
                                       ("users/count", f"{api}/users/count", "application/json"),
                                       ("serverinfo", f"{kc}/admin/serverinfo", "application/json"),
                                       ("groups Accept */*", f"{api}/groups?{page}", "*/*")]:
                status, hdrs, body = self.net.call(url, bearer=st["admin"], accept=accept)
                out.append(f"{label} HTTP {status}" + ("" if status == 200 else f" ({answer(hdrs, body)})"))
            return ("facts, not checks: " + "; ".join(out),)

        def admin_entry():
            miss = admin_entry_missing(st["claims"], api)
            if miss:
                raise Fail(f"expected {' and '.join(miss)} in the console token, as the admin REST API requires since 26.8.2; "
                           f"came scope={st['claims'].get('scope')!r} aud={st['claims'].get('aud')}")
            return (f"scope kc-admin-api and aud {api} present",)

        def own_groups():
            status, top = admin(f"/groups?{page}")
            fac = named(top or [], a.factory) if status == 200 else None
            if not fac:
                raise Fail(f"expected 200 with the group {a.factory} among the visible top-level groups, came {came(status)}")
            status, kids = admin(f"/groups/{fac['id']}/children?{page}")
            own = named(kids or [], a.stream) if status == 200 else None
            if not own:
                raise Fail(f"expected 200 with {a.stream} among the children of /{a.factory}, came {came(status)}")
            status, leaves = admin(f"/groups/{own['id']}/children?{page}")
            leaf = {r: named(leaves or [], r) for r in roles} if status == 200 else {}
            if not all(leaf.get(r) for r in roles):
                raise Fail(f"expected 200 with the groups {list(roles)} under /{a.factory}/{a.stream}, came {came(status)}")
            counts, held = {}, {"member": [], "lead": []}
            for r in roles:
                status, members = admin(f"/groups/{leaf[r]['id']}/members?{page}")
                if status != 200 or not isinstance(members, list):
                    raise Fail(f"expected 200 with the members of /{a.factory}/{a.stream}/{r}, came {came(status)}")
                counts[r] = len(members)
                for u in members:
                    if u.get("username") == a.member:
                        held["member"].append(r)
                        st["member_id"] = u.get("id")
                    if u.get("username") == user:
                        held["lead"].append(r)
            if not held["member"] or "lead" not in held["lead"]:
                raise Fail(f"expected the member in an access group and the lead in lead, came member in {held['member']}, lead in {held['lead']}")
            st.update(factory_id=fac["id"], siblings=sorted(g.get("name") for g in kids), leaf=leaf, member_roles=held["member"])
            return (f"children of /{a.factory} visible: {st['siblings']}; members of /{a.factory}/{a.stream}/{{admin,gitops,lead}} 200 "
                    f"counts={counts}; member in {held['member']}, lead in {held['lead']}",)

        def refusals():
            o, facts = a.other_stream, []
            if o in st["siblings"]:
                raise Fail(f"expected Stream {o} not to be visible under /{a.factory}, it is listed")
            facts.append(f"{o} not listed under /{a.factory}")
            seen = []
            for path in [f"{a.factory}/{o}"] + [f"{a.factory}/{o}/{r}" for r in roles]:
                status, _ = admin("/group-by-path/" + urllib.parse.quote(path, safe="/"))
                if status not in (403, 404):
                    raise Fail(f"expected 403 or 404 for group-by-path /{path}, came {came(status)}")
                seen.append(str(status))
            facts.append(f"group-by-path /{a.factory}/{o} and its 3 groups refused ({','.join(seen)})")
            if a.other_group_id:
                status, _ = admin(f"/groups/{urllib.parse.quote(a.other_group_id)}/members?{page}")
                if status != 403:
                    raise Fail(f"expected 403 for the members of --other-group-id, came {came(status)}")
                facts.append("members of --other-group-id 403")
            else:
                print("SKIP lead/other-group-id: --other-group-id not set", flush=True)
            status, _ = admin(f"/groups/{st['factory_id']}/members?{page}")
            if status != 403:
                raise Fail(f"expected 403 for the members of /{a.factory}, came {came(status)}")
            facts.append(f"members of /{a.factory} 403")
            status, _ = admin("/users?first=0&max=1&briefRepresentation=true")
            if status != 403:
                raise Fail(f"expected 403 for the user list, came {came(status)}")
            facts.append("user list 403")
            return ("; ".join(facts),)

        def read_only_access():
            # Strictly read-only Keycloak check (Issue #111, SPEC 4.4): verify via GET /groups/{id} access flags
            # that the lead has neither manage nor manageMembership on any Stream leaf group (zero mutating requests).
            checked = []
            for r in roles:
                status, grp = admin(f"/groups/{st['leaf'][r]['id']}?briefRepresentation=false")
                if status != 200 or not isinstance(grp, dict):
                    raise Fail(f"expected 200 with group representation for /{a.factory}/{a.stream}/{r}, came {came(status)}")
                acc = grp.get("access")
                if not isinstance(acc, dict):
                    raise Fail(f"expected access map on /{a.factory}/{a.stream}/{r}, came {acc!r}")
                if acc.get("manage") is not False or acc.get("manageMembership") is not False or ("manageMembers" in acc and acc.get("manageMembers") is not False):
                    raise Fail(f"expected read-only access (manage=false, manageMembership=false) on /{a.factory}/{a.stream}/{r}, came {acc!r}")
                checked.append(f"{r}(manage={acc.get('manage')},manageMembership={acc.get('manageMembership')})")
            return ("read-only group access verified via GET: " + ", ".join(checked),)

        return ([("console-token", console_token)] + ([("diagnose", diagnose)] if a.diagnose else [])
                + [("admin-entry", admin_entry), ("own-groups", own_groups), ("refusals", refusals), ("read-only-access", read_only_access)])

    def app_steps(self, jar, user, password, member):
        """Walk a person through https://<stream>.<appDomain><path> behind the entry apps listener and Stream login proxy."""
        a = self.a
        host = f"{a.stream}.{a.app_domain}"
        origin_ = f"https://{host}"
        start = f"{origin_}{a.app_path}"
        callback = f"{origin_}/oauth2/callback"
        client = f"stream-{a.stream}-apps"
        st = {"seen": []}

        def call(url):
            status, hdrs, body = self.net.call(url, jar=jar)
            st["seen"].append((url, hdrs, body))
            return status, hdrs, body

        def app_start():
            status, hdrs, _ = call(start)
            url, q = expect_redirect(status, hdrs.get("Location"), start, f"{self.issuer}/protocol/openid-connect/auth")
            if q.get("client_id") != client or q.get("redirect_uri") != callback or q.get("code_challenge_method") != "S256" or not q.get("state") or not q.get("nonce"):
                raise Fail(f"expected client_id={client} redirect_uri={callback} PKCE S256, state and nonce, came client_id={q.get('client_id')} "
                           f"redirect_uri={q.get('redirect_uri')} method={q.get('code_challenge_method')}")
            if not any(c.name.startswith("__Host-ws_app") for c in jar):
                raise Fail("expected a __Host-ws_app* CSRF cookie from the login proxy, none came")
            st["auth"], st["state"] = url, q["state"]
            return (f"302 to {show(url)} client_id={client} state=present pkce=S256 nonce=present scope={q.get('scope')!r}",)

        def app_login():
            url, q, form_seen = self.sign_in(st["auth"], jar, user, password, callback)
            if q.get("state") != st["state"] or not q.get("code"):
                raise Fail("expected the callback with the same state and a code, came " + (q.get("error") or "another state or no code"))
            st["callback"] = url
            return (f"login form {'posted' if form_seen else 'skipped (session)'}, 302 to {show(url)} with code, state matches",)

        def app_callback():
            status, hdrs, _ = call(st["callback"])
            session = [c.name for c in jar if c.name.startswith("__Host-ws_app") and not c.name.endswith("_csrf")]
            if member:
                expect_redirect(status, hdrs.get("Location"), st["callback"], start)
                if not session:
                    raise Fail("expected the session cookie __Host-ws_app after the callback, none came")
                return (f"callback 302 to {show(start)} with session cookie __Host-ws_app",)
            if status != 403 or session:
                raise Fail(f"expected 403 and no session for a person outside {a.app_roles}, came HTTP {status} session={'yes' if session else 'no'}")
            return ("403 after the login, no session cookie (--allowed-group)",)

        def app_request():
            status, hdrs, body = call(start)
            if not member:
                expect_redirect(status, hdrs.get("Location"), start, f"{self.issuer}/protocol/openid-connect/auth")
                return ("302 to the identity service again: no session, the application is never reached",)
            if status != 200:
                raise Fail(f"expected 200 from the application, came HTTP {status} ({answer(hdrs, body)})")
            try:
                seen = json.loads(body)
            except ValueError:
                raise Fail("expected the echo application's JSON, came something else")
            r = app_received(seen, a.stream, client, a.app_roles, a.group_claim)
            if r["missing"]:
                raise Fail("expected at the application " + "; ".join(r["missing"]))
            return (f"200 from the application at {seen.get('path')}: {r['facts']}",)

        def app_no_token():
            hits = app_browser_hits(st["seen"])
            if hits:
                raise Fail(f"expected no token, key or cookie but __Host-ws_app* in what reached the browser, came {', '.join(hits)}")
            return (f"searched {len(st['seen'])} responses of {host} (headers, cookies, bodies) for JWTs, private keys and cookies: 0 hits; "
                    f"cookies only {sorted({c.name.split('_csrf')[0][:13] for c in jar if c.name.startswith('__Host-ws_app')})}",)

        return [("app-start", app_start), ("app-login", app_login), ("app-callback", app_callback),
                ("app-request", app_request), ("app-no-token", app_no_token)]

    def console_login(self, jar, user, password):
        """Log in to Keycloak's security-admin-console client with PKCE S256 and fragment response mode."""
        a = self.a
        console = f"{a.identity_url.rstrip('/')}/admin/{a.realm}/console/"
        status, _, _ = self.net.call(console, jar=jar)
        if status != 200:
            raise Fail(f"expected 200 for the admin console {show(console)}, came HTTP {status}")
        verifier, challenge = pkce()
        state, client = secrets.token_urlsafe(16), "security-admin-console"
        q = urllib.parse.urlencode({"client_id": client, "redirect_uri": console, "response_type": "code", "response_mode": "fragment",
                                    "scope": "openid", "state": state, "nonce": secrets.token_urlsafe(16),
                                    "code_challenge": challenge, "code_challenge_method": "S256"})
        _, back, form_seen = self.sign_in(f"{self.issuer}/protocol/openid-connect/auth?{q}", jar, user, password, console)
        if back.get("state") != state or not back.get("code"):
            raise Fail("expected the console redirect with the same state and a code, came " + (back.get("error") or "another state or no code"))
        status, _, body = self.net.call(f"{self.issuer}/protocol/openid-connect/token", "POST", accept="application/json", form={
            "grant_type": "authorization_code", "code": back["code"], "redirect_uri": console, "client_id": client, "code_verifier": verifier})
        try:
            at = json.loads(body)["access_token"] if status == 200 else None
        except (ValueError, KeyError):
            at = None
        if not at:
            raise Fail(f"expected 200 with an access_token from {client}, came HTTP {status}")
        return at, claims(at), form_seen


def parse_args(argv):
    e = os.environ.get
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--selftest", action="store_true", help="check the parsers and helpers offline, then exit")
    p.add_argument("--entry", default=e("PERSON_CHECK_ENTRY"), help="local end of the port-forward to svc/entry, <ip>:<port>")
    p.add_argument("--domain", default=e("PERSON_CHECK_DOMAIN"), help="entry domain, spec.eintritt.domain")
    p.add_argument("--entry-port", type=int, default=int(e("PERSON_CHECK_ENTRY_PORT", "443")), help="port the browser uses, spec.workspaces.connect.entryPort (default 443)")
    p.add_argument("--connect-host", default=e("PERSON_CHECK_CONNECT_HOST"), help="connect page host (default connect.<domain>)")
    p.add_argument("--connect-client", default=e("PERSON_CHECK_CONNECT_CLIENT"), help="expected spec.workspaces.connect.clientId (optional)")
    p.add_argument("--identity-url", default=e("PERSON_CHECK_IDENTITY_URL"), help="identity service URL, e.g. https://keycloak.zentrale.svc.cluster.local:8443")
    p.add_argument("--realm", default=e("PERSON_CHECK_REALM"), help="spec.identity.realm")
    p.add_argument("--group-claim", default=e("PERSON_CHECK_GROUP_CLAIM", "groups"), help="spec.identity.groupClaim (default groups)")
    p.add_argument("--resolve", action="append", default=(e("PERSON_CHECK_RESOLVE") or "").split(), help="<host>=<ip>:<port>, repeatable")
    p.add_argument("--ca", default=e("PERSON_CHECK_CA"), help="CA bundle for the identity service and the connect page")
    p.add_argument("--stream-ca", default=e("PERSON_CHECK_STREAM_CA"), help="Stream API CA, used only if the member's kubeconfig gave none")
    p.add_argument("--stream", default=e("PERSON_CHECK_STREAM"), help="Stream name")
    p.add_argument("--login-redirect", default=e("PERSON_CHECK_LOGIN_REDIRECT", "http://localhost:8000"), help="redirect URI of stream-<name>-login (kubelogin default)")
    p.add_argument("--member", default=e("PERSON_CHECK_MEMBER"))
    p.add_argument("--member-password-env", default=e("PERSON_CHECK_MEMBER_PASSWORD_ENV", "PERSON_CHECK_MEMBER_PASSWORD"))
    p.add_argument("--outsider", default=e("PERSON_CHECK_OUTSIDER"))
    p.add_argument("--outsider-password-env", default=e("PERSON_CHECK_OUTSIDER_PASSWORD_ENV", "PERSON_CHECK_OUTSIDER_PASSWORD"))
    p.add_argument("--lead", default=e("PERSON_CHECK_LEAD"), help="optional third person, only in /<factory>/<stream>/lead")
    p.add_argument("--lead-password-env", default=e("PERSON_CHECK_LEAD_PASSWORD_ENV", "PERSON_CHECK_LEAD_PASSWORD"))
    p.add_argument("--factory", default=e("PERSON_CHECK_FACTORY"), help="spec.factory, first segment of the group scheme (with --lead)")
    p.add_argument("--other-stream", default=e("PERSON_CHECK_OTHER_STREAM"), help="another Stream whose groups the lead must not read (with --lead)")
    p.add_argument("--other-group-id", default=e("PERSON_CHECK_OTHER_GROUP_ID"), help="optional id of one of its groups, for a direct members request")
    p.add_argument("--app-domain", default=e("PERSON_CHECK_APP_DOMAIN"), help="spec.eintritt.appDomain: adds the application steps")
    p.add_argument("--app-path", default=e("PERSON_CHECK_APP_PATH", "/"), help="the application's declared path (default /)")
    p.add_argument("--app-roles", default=e("PERSON_CHECK_APP_ROLES", "admin"), help="the Stream's applicationRoles, comma-separated (default admin)")
    p.add_argument("--apply", default=e("PERSON_CHECK_APPLY"), help="a manifest the member applies to its Stream (server-side apply) before the application steps")
    p.add_argument("--apply-wait", type=int, default=int(e("PERSON_CHECK_APPLY_WAIT", "180")), help="seconds to wait for its Deployments (default 180)")
    p.add_argument("--diagnose", action="store_true", default=bool(e("PERSON_CHECK_DIAGNOSE")), help="print admin API facts for the lead and the member")
    p.add_argument("--timeout", type=float, default=float(e("PERSON_CHECK_TIMEOUT", "20")))
    a = p.parse_args(argv)
    if a.selftest:
        return a
    need = ["entry", "domain", "identity_url", "realm", "ca", "stream", "member", "outsider"] + (["factory", "other_stream"] if a.lead else [])
    miss = [n for n in need if not getattr(a, n)]
    if miss:
        p.error("missing: " + ", ".join("--" + n.replace("_", "-") for n in miss))
    a.connect_host = (a.connect_host or f"connect.{a.domain}").lower()
    a.app_roles = [r for r in (a.app_roles or "").split(",") if r]
    if a.app_domain and not re.fullmatch(r"/([A-Za-z0-9_~-][A-Za-z0-9._~-]*/)*", a.app_path):
        p.error("--app-path must start and end with / and hold only URL-safe segments")
    if a.stream_ca:
        with open(a.stream_ca, encoding="utf-8") as fh:
            a.stream_ca_pem = fh.read()
    else:
        a.stream_ca_pem = None
    a.apply_docs = []
    if a.apply:
        with open(a.apply, encoding="utf-8") as fh:
            text = fh.read()
        if "<registry>" in text:
            p.error(f"{a.apply} still holds <registry>: fill in the installation's registry first")
        a.apply_docs = split_docs(text)
        heads = [doc_head(d) for d in a.apply_docs]
        bad = [n for n, h in enumerate(heads, 1) if not (h["apiVersion"] and h["kind"] and h["name"]) or (h["kind"] == "Deployment" and not h["namespace"])]
        if not a.apply_docs or bad:
            p.error(f"{a.apply}: expected documents with apiVersion, kind, metadata.name (a Deployment also metadata.namespace); "
                    f"documents {bad or 'none'} lack them")
    return a


def main(argv):
    a = parse_args(argv)
    if a.selftest:
        return selftest()
    entry = parse_addr(a.entry)
    routes = parse_resolve(a.resolve)
    routes.setdefault(a.connect_host, entry)
    routes.setdefault(f"{a.stream}.{a.domain}".lower(), entry)
    if a.app_domain:
        routes.setdefault(f"{a.stream}.{a.app_domain}".lower(), entry)
    ctx = ssl.create_default_context(cafile=a.ca)
    w = Walk(a, Net(routes, ctx, a.timeout))
    w.person("member", a.member, a.member_password_env, "member")
    if w.stopped:
        print("FAIL STOP: the Stream refused the member's manifest (above, in full); outsider and lead not run", flush=True)
        return 1
    w.person("outsider", a.outsider, a.outsider_password_env, "outsider")
    if a.lead:
        w.person("lead", a.lead, a.lead_password_env, "lead")
    else:
        print("SKIP lead/*: --lead not set", flush=True)
    print("ok all steps" if w.ok else "FAIL at least one step", flush=True)
    return 0 if w.ok else 1


# --- selftest ----------------------------------------------------------------------------------------------------


def selftest():
    n = 0

    def check(cond, what):
        nonlocal n
        n += 1
        if not cond:
            raise AssertionError(what)

    def raises(fn, what):
        try:
            fn()
        except Fail:
            check(True, what)
            return
        check(False, what)

    kc = """<html><head><title>Sign in to probe</title></head><body>
    <form id="kc-locale" action="/x" method="get"><input type="hidden" name="kc_locale" value="en"></form>
    <form id="kc-form-login" onsubmit="login.disabled = true; return true;"
      action="https://keycloak.zentrale.svc.cluster.local:8443/realms/probe/login-actions/authenticate?session_code=a&amp;execution=b&amp;client_id=workspace-connect&amp;tab_id=c" method="post">
      <input tabindex="1" id="username" name="username" value="" type="text" autofocus autocomplete="off">
      <input tabindex="2" id="password" name="password" type="password" autocomplete="off">
      <input type="hidden" id="id-hidden-input" name="credentialId" value="">
    </form></body></html>"""
    action, fields = login_form(kc)
    check(action.endswith("client_id=workspace-connect&tab_id=c") and "&amp;" not in action, "form action unescaped")
    check(fields == {"credentialId": ""}, "hidden inputs only, decoy form ignored")
    check(login_form("<form action='/a' method='post'><input name='q'></form>") is None, "no password field: no login form")
    check(login_form("<form method='post'><input type='password' name='p'></form>") is None, "no action: no login form")
    check(page_feedback('<span id="input-error" class="x">Invalid username or password.</span>') == "Invalid username or password.", "feedback text")
    check(page_feedback("<title>Update password</title>") == "Update password", "feedback falls back to the title")

    iss = "https://keycloak.zentrale.svc.cluster.local:8443/realms/probe"
    con = "https://connect.probe.example:9443"
    url, q = expect_redirect(302, f"{iss}/protocol/openid-connect/auth?client_id=c&state=s", f"{con}/", f"{iss}/protocol/openid-connect/auth")
    check(q == {"client_id": "c", "state": "s"}, "redirect query")
    url, _ = expect_redirect(302, "/", f"{con}/oauth2/callback?code=x", f"{con}/")
    check(url == f"{con}/", "relative redirect joined")
    _, q = expect_redirect(302, "http://localhost:8000?state=s&code=k", iss, "http://localhost:8000")
    check(q["code"] == "k", "loopback redirect without path")
    check(origin("https://connect.probe.example/") == origin("https://connect.probe.example:443/x"), "default port")
    raises(lambda: expect_redirect(302, "https://evil.example:9443/oauth2/callback", iss, f"{con}/oauth2/callback"), "wrong host")
    raises(lambda: expect_redirect(302, "https://connect.probe.example/oauth2/callback", iss, f"{con}/oauth2/callback"), "wrong port")
    raises(lambda: expect_redirect(302, "http://connect.probe.example:9443/oauth2/callback", iss, f"{con}/oauth2/callback"), "http instead of https")
    raises(lambda: expect_redirect(302, f"{con}/oauth2/other", iss, f"{con}/oauth2/callback"), "wrong path")
    raises(lambda: expect_redirect(200, None, iss, f"{con}/"), "not a redirect")
    raises(lambda: expect_redirect(302, None, iss, f"{con}/"), "redirect without Location")
    check(show(f"{con}/oauth2/callback?code=secret") == f"{con}/oauth2/callback", "show drops the query")

    # RFC 7636 appendix B
    check(pkce("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk")[1] == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM", "PKCE S256 vector")
    v, c = pkce()
    check(43 <= len(v) <= 128 and re.fullmatch(r"[A-Za-z0-9_-]+", v) and "=" not in c and len(c) == 43, "PKCE verifier and challenge form")

    kcfg = """apiVersion: v1
kind: Config
clusters:
  - name: nexus-probe
    cluster:
      server: https://probe.probe.example:9443
      tls-server-name: probe.probe.example
      certificate-authority-data: Q0E=
users:
  - name: nexus-probe-oidc
    user:
      exec:
        args:
          - oidc-login
          - get-token
          - --oidc-issuer-url=https://keycloak.zentrale.svc.cluster.local:8443/realms/probe
          - --oidc-client-id=stream-probe-login
          - --oidc-pkce-method=S256
          - --certificate-authority-data=SUQ=
"""
    k = parse_kubeconfig(kcfg)
    check(k["server"] == "https://probe.probe.example:9443" and k["tlsServerName"] == "probe.probe.example", "kubeconfig server")
    check(k["ca"] == "Q0E=" and k["client"] == "stream-probe-login" and k["issuer"] == iss and k["pkce"] and k["noSecret"], "kubeconfig exec")
    check(not parse_kubeconfig(kcfg + "    token: abc\n")["noSecret"], "kubeconfig with a token is caught")

    kcb = "https://keycloak.zentrale.svc.cluster.local:8443"
    _, q = expect_redirect(302, f"{kcb}/admin/probe/console/#state=s&session_state=t&code=k", iss, f"{kcb}/admin/probe/console/")
    check(q.get("code") == "k" and q.get("state") == "s", "code from a fragment redirect (response_mode=fragment)")

    pem = "-----BEGIN CERTIFICATE-----\nMIIBszCCAVmgAwIBAgIUQ0E=\n-----END CERTIFICATE-----\n"
    clean = kcfg.replace("Q0E=", base64.b64encode(pem.encode()).decode())
    hits, certs = secret_hits(clean)
    check(sum(hits.values()) == 0 and certs == 1, f"clean kubeconfig: no hit, one CA block ({hits})")
    hits, _ = secret_hits('<p>Short-lived per-Stream OIDC tokens (&le; 900 s, PKCE S256). Zero static tokens or private keys.</p>')
    check(sum(hits.values()) == 0, f"page prose is no hit ({hits})")
    key = base64.b64encode(b"-----BEGIN EC PRIVATE KEY-----\nAAAA\n-----END EC PRIVATE KEY-----\n").decode()
    dirty = clean + f"    client-key-data: {key}\n    token: abc\n" + "Authorization: Bearer abcdefghijkl\n--oidc-client-secret=x --id-token=y refresh_token\n" + "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ4In0.c2ln"
    hits, _ = secret_hits(dirty)
    for name in ("private-key", "kubeconfig-credential", "authorization", "client-secret", "id-token", "refresh-token", "jwt"):
        check(hits[name] >= 1, f"secret search finds {name}")

    class H(dict):
        def get(self, k, d=None):
            return dict.get(self, k, d)
    jwt = "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ4In0.c2ln"
    ans = answer(H({"WWW-Authenticate": 'Bearer realm="probe", error="invalid_token"'}), "{\"error\":\"HTTP 401\",\n \"t\":\"" + jwt + "\"}" + "x" * 300)
    check("invalid_token" in ans and "<jwt>" in ans and jwt not in ans and len(ans) < 320, "refusal answer masked and cut")
    tf = token_facts({"typ": "Bearer", "iss": iss, "azp": "security-admin-console", "sid": "s", "exp": 900, "iat": 0, "scope": "openid"}, iss)
    check("iss-matches=yes" in tf and "sid=present" in tf and "sub=absent" in tf and "lifetime=900s" in tf and "'sid'" in tf and "=s " not in tf, "token facts")

    adm = "https://keycloak.zentrale.svc.cluster.local:8443/admin/realms/probe"
    check(admin_entry_missing({"scope": "openid email profile", "aud": None}, adm) == ["scope kc-admin-api", f"aud {adm}"], "admin entry: both missing")
    check(admin_entry_missing({"scope": "openid kc-admin-api", "aud": [adm, "x"]}, adm) == [], "admin entry: present")
    check(admin_entry_missing({"scope": "openid kc-admin-api", "aud": adm}, adm) == [], "admin entry: aud as a string")

    good = {"path": "/", "user": "u", "groups": "/f/gamma/admin,/forgejo",
            "headers": ["Host", "X-Forwarded-Access-Token", "X-Forwarded-User", "X-Forwarded-Email", "X-Forwarded-Groups", "X-Forwarded-Preferred-Username", "Cookie"],
            "token": {"present": True, "azp": "stream-gamma-apps", "aud": ["account"], "human": True, "lifetime": 900}}
    check(app_received(good, "gamma", "stream-gamma-apps", ["admin"])["missing"] == [], "app: what a member's application receives")
    bad = dict(good, groups="/f/beta/admin", token=dict(good["token"], aud=["stream-gamma"], groups=["/f/gamma/admin"]))
    m = app_received(bad, "gamma", "stream-gamma-apps", ["admin"])["missing"]
    check(len(m) == 3 and any("aud" in x for x in m) and any("group in the access token" in x for x in m), f"app: wrong token and group found ({m})")
    hd = http.client.HTTPMessage()
    hd["Set-Cookie"] = "__Host-ws_app=v; Path=/; Secure"
    check(app_browser_hits([("https://gamma.apps.example/", hd, '{"token": {"present": true}}')]) == [], "app: clean responses")
    hd2 = http.client.HTTPMessage()
    hd2["Set-Cookie"] = "KEYCLOAK_IDENTITY=x; Path=/"
    hd2["X-Forwarded-Access-Token"] = "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ4In0.c2ln"
    check(len(app_browser_hits([("https://gamma.apps.example/", hd2, "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ4In0.c2ln")])) == 3, "app: cookie, header and body hits")

    grp = [{"id": "1", "name": "probe"}, {"id": "2", "name": "kata-probe"}]
    check(named(grp, "probe") == {"id": "1", "name": "probe"} and named(grp, "x") is None and named(grp + grp, "probe") is None, "named group lookup")

    pg = '<article class="mb-karte stream-card" data-stream="probe">x</article><article class="mb-karte stream-card" data-stream="b">'
    check(page_streams(pg) == ["b", "probe"] and page_streams("<h3>No accessible Streams</h3>") == [], "page streams")

    tok = "e30." + b64url(json.dumps({"aud": "stream-probe", "groups": ["/f/probe/admin"]}).encode()) + ".sig"
    check(claims(tok)["groups"] == ["/f/probe/admin"] and as_list(claims(tok)["aud"]) == ["stream-probe"], "claims decode")

    r = parse_resolve(["Keycloak.zentrale.svc.cluster.local=127.0.0.1:8443", "h=[::1]:9443"])
    check(r == {"keycloak.zentrale.svc.cluster.local": ("127.0.0.1", 8443), "h": ("::1", 9443)}, "resolve pairs")
    for bad_resolve in (["nohost"], ["h=127.0.0.1"], ["=1.2.3.4:5"]):
        try:
            parse_resolve(bad_resolve)
            check(False, f"bad resolve {bad_resolve} accepted")
        except ValueError:
            check(True, "bad resolve refused")

    jar = http.cookiejar.CookieJar()
    req = urllib.request.Request(f"{con}/")
    msg = http.client.HTTPMessage()
    msg["Set-Cookie"] = "__Host-ws_connect_ab_csrf=v; Path=/; Secure; HttpOnly; SameSite=Lax"

    class R:
        def info(self):
            return msg
    jar.extract_cookies(R(), req)
    nxt = urllib.request.Request(f"{con}/oauth2/callback")
    jar.add_cookie_header(nxt)
    check(nxt.unredirected_hdrs.get("Cookie") == "__Host-ws_connect_ab_csrf=v", "cookie jar keeps the __Host- cookie")
    other = urllib.request.Request("https://keycloak.zentrale.svc.cluster.local:8443/")
    jar.add_cookie_header(other)
    check("Cookie" not in other.unredirected_hdrs, "cookie stays on its host")

    # apply-manifest: documents, heads, URL paths, outcomes, refusals (synthetic API answers using placeholder account)
    acct = "999988887777"
    man = ("# a comment before the first document\n---\napiVersion: v1\nkind: Namespace\nmetadata:\n  # its name\n  name: \"web\"  # quoted\n"
           "  labels:\n    name: not-this\n---\n# only a comment\n---\napiVersion: apps/v1\nkind: Deployment\n"
           "metadata: {name: echo, labels: {app: echo, name: x}, namespace: 'web'}\nspec:\n  replicas: 1\n...\n---\n"
           "apiVersion: v1\nkind: Service\nmetadata: {name: echo}\n")
    docs = split_docs(man)
    check(len(docs) == 3 and docs[0].startswith("apiVersion: v1\nkind: Namespace") and "..." not in docs[1], "documents split, empty and comment-only dropped")
    check(doc_head(docs[0]) == {"apiVersion": "v1", "kind": "Namespace", "name": "web", "namespace": None}, "block metadata, nested name ignored")
    check(doc_head(docs[1]) == {"apiVersion": "apps/v1", "kind": "Deployment", "name": "echo", "namespace": "web"}, "flow metadata with nested maps")
    check(doc_head(docs[2])["namespace"] is None, "no namespace")
    core = {"resources": [{"name": "namespaces", "kind": "Namespace", "namespaced": False}, {"name": "namespaces/status", "kind": "Namespace", "namespaced": False},
                          {"name": "services", "kind": "Service", "namespaced": True}]}
    apps = {"resources": [{"name": "deployments/scale", "kind": "Scale", "namespaced": True}, {"name": "deployments", "kind": "Deployment", "namespaced": True}]}
    check(group_path("v1") == "/api/v1" and group_path("apps/v1") == "/apis/apps/v1", "group paths")
    check(resource_path(doc_head(docs[0]), core) == "/api/v1/namespaces/web", "cluster-scoped path")
    check(resource_path(doc_head(docs[1]), apps) == "/apis/apps/v1/namespaces/web/deployments/echo", "namespaced path")
    for head, disc, what in ((doc_head(docs[2]), core, "namespaced without namespace"), ({"apiVersion": "v1", "kind": "Pod", "name": "p", "namespace": "w"}, core, "unserved kind")):
        try:
            resource_path(head, disc)
            check(False, what + " accepted")
        except Fail:
            check(True, what + " refused")
    check([outcome("absent", 200, "5"), outcome("4", 201, "5"), outcome("4", 200, "4"), outcome("4", 200, "5"), outcome(None, 200, "5")[:10]]
          == ["created", "created", "unchanged", "configured", "configured"], "apply outcomes")
    vap = json.dumps({"kind": "Status", "status": "Failure", "reason": "Invalid", "code": 422, "details": {"name": "echo", "kind": "deployments"},
                      "message": "deployments.apps \"echo\" is forbidden: ValidatingAdmissionPolicy 'stream-images' with binding 'stream-images' denied request: "
                                 f"image {acct}.dkr.ecr.eu-central-1.amazonaws.com/x is not from the mirror"})
    by, text = refusal(422, vap)
    check(by == "admission" and "stream-images" in text and "denied request: image <acct>.dkr" in text and acct not in text
          and "details={\"kind\": \"deployments\"" in text and "reason=Invalid" in text, "policy refusal in full, account masked")
    hook = json.dumps({"kind": "Status", "code": 400, "reason": "BadRequest", "message": "admission webhook \"validate.kyverno.svc-fail\" denied the request: policy require-limits: no limits"})
    check(refusal(400, hook)[0] == "admission" and "require-limits" in refusal(400, hook)[1], "webhook refusal")
    rbac = json.dumps({"kind": "Status", "code": 403, "reason": "Forbidden", "message": "namespaces is forbidden: User \"m\" cannot create resource \"namespaces\" in API group \"\" at the cluster scope"})
    check(refusal(403, rbac)[0] == "rbac" and "cannot create resource" in refusal(403, rbac)[1], "rbac refusal")
    check(refusal(502, "<html>bad gateway</html>") == ("other", "HTTP 502 body='<html>bad gateway</html>'"), "refusal without a Status")
    dep = {"metadata": {"generation": 2}, "spec": {"replicas": 1}, "status": {"observedGeneration": 2, "updatedReplicas": 1, "availableReplicas": 1, "readyReplicas": 1,
           "conditions": [{"type": "Available", "status": "True", "reason": "MinimumReplicasAvailable", "message": "ok"}]}}
    check(deploy_state(dep)[0] and not deploy_state(dep)[2], "deployment available")
    check(not deploy_state(dict(dep, metadata={"generation": 3}))[0], "deployment not yet observed")
    fail = {"spec": {"replicas": 1}, "status": {"conditions": [{"type": "ReplicaFailure", "status": "True", "reason": "FailedCreate",
            "message": "pods \"echo-1\" is forbidden: violates PodSecurity \"restricted:latest\": allowPrivilegeEscalation != false"}]}}
    ok, facts, failure = deploy_state(fail)
    check(not ok and failure and "allowPrivilegeEscalation" in facts, "replica failure seen with its message")
    pods = {"items": [{"metadata": {"name": "echo-1"}, "status": {"containerStatuses": [{"name": "echo", "state": {"waiting": {"reason": "ImagePullBackOff",
             "message": f"Back-off pulling image {acct}.dkr.ecr.eu-central-1.amazonaws.com/spiegel/x"}}}]}},
             {"metadata": {"name": "echo-2"}, "status": {"conditions": [{"type": "PodScheduled", "status": "False", "reason": "Unschedulable", "message": "0/2 nodes"}]}}]}
    pw = pod_waits(pods)
    check("echo-1/echo ImagePullBackOff" in pw and "<acct>" in pw and acct not in pw and "echo-2 PodScheduled=False Unschedulable" in pw, "pod reasons")
    check(pod_waits({"items": []}) == "0 pods, none reports a waiting container", "no pods")

    print(f"ok selftest: {n} checks")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
