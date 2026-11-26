#!/usr/bin/env python3
"""Idempotent bootstrap of the layer's part of an installation's Forgejo (docs/SPEC.md 4.8).

    bootstrap.py [--dry-run] [--rotate] [--connect 127.0.0.1:PORT] INSTALLATION

INSTALLATION is a standalone installation of infra/installationen whose manifest has spec.git. Through the Forgejo REST API
it writes the organisation and the private repository of spec.git.declarationRepo with the first commit tombstones.yaml,
its issues unit and the board's labels kind/epic and kind/task, the team the Keycloak group /forgejo maps to (write on code,
pull requests and issues; and, for a throw-away probe whose spec.identity.probeUser carries /forgejo,
creates that non-admin user in Forgejo and adds it to team deklaration so headless probes can merge pull requests), then the
protection of main (no push; merge restricted to that team; the status <spec.git.statusContext>/check once main holds
installation.yaml), Argo CD's read-only account and the controller's Git status account (write on this repository only, scopes
write:repository and write:issue; decision 18) with their tokens in Secrets Manager, a token whose scopes differ from the
declared ones replaced by the next run, and the webhook for push, pull request and review to the
layer's controller Service (WEBHOOK), signed with the key infra/external-secrets generated in Secrets Manager. A missing
container or an unreadable value there fails the run; a second run changes nothing.
--rotate (docs/SPEC.md 6.8) first replaces the webhook with the key from Secrets Manager (requiring the controller's
Kubernetes Secret to hold the new key and every Ready workspace-controller pod to have started strictly after that update,
creating the new hook, proving webhook_authenticated with secret_slot: current via a test delivery, then deleting the old
hook, since Forgejo 15.0.11 PATCH ignores config.secret), and only then deletes each technical account with all its tokens
and makes it again with one new token in Secrets Manager.
--dry-run reads, then prints only the writes it would
make (method and path, never a body). It reaches the installation's Forgejo through its own
`kubectl --context INSTALLATION -n zentrale port-forward service/forgejo :8444` on a free local port, closed at the end;
--connect names another loopback forward.
The admin token and the CA come from Kubernetes Secrets at run time, never from a file or an argument;
no secret value is ever printed. Exit 0 done, 1 Forgejo or cluster failed, 2 input refused.
"""
import argparse
import base64
import contextlib
import datetime
import hmac
import importlib.util
import http.client
import json
import pathlib
import re
import signal
import secrets
import socket
import ssl
import subprocess
import sys
import threading
import time

HERE = pathlib.Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("installationen_check", HERE.parent / "installationen" / "check.py")
installationen = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(installationen)
HOST, PORT = "forgejo.zentrale.svc.cluster.local", 8444
ADMIN = ("zentrale", "forgejo-bau-admin", "token")  # standing admin token; the Job forgejo-admin of infra/zentrale creates it
CA = ("zentrale", "forgejo-tls", "ca.crt")
# shortcut: Service name, port and path are the defaults of the layer's chart charts/installation (controller.ports.webhook,
# the controller's /webhooks/git), plain HTTP inside the cluster with an HMAC signature; replace when its installation.yaml carries them.
WEBHOOK = "http://workspace-controller.{namespace}.svc.cluster.local:8080/webhooks/git"
BRANCH = "main"
# The first commit of the declaration repository is the layer's empty tombstones.yaml (its
# docs/guide/examples/first-stream/tombstones.yaml); the team the login maps /forgejo to; Argo CD's reading account, whose
# name is also its container's in infra/external-secrets and the key the release zentrale reads; and the controller's Git
# status account (decision 18), whose token lands in <controller.namespace>/git-token.
TOMBSTONES = b"schema: workspaces/v1\ntombstones: []\n"
SCHICHT_TEAM = "deklaration"
SCHICHT_LESER = "argocd-deklaration"
SCHICHT_CONTROLLER = "workspace-controller-git"
# Repository settings of the declaration repository besides private: Forgejo's EditRepoOption fields, each also returned by
# GET /repos (modules/structs/repo.go of the forgejo branch; not tried against 15.0.11), so a run after the first writes none.
MERGE = {"allow_merge_commits": True, "allow_squash_merge": True, "allow_rebase": False, "allow_rebase_explicit": False,
         "allow_fast_forward_only_merge": False, "default_merge_style": "merge"}
SCHICHT_KERN = "nexus-kernel-git"
# The board (layer SPEC.md 4.2, D23): the declaration repository's issues, typed by the layer's default labels of
# installation.board, which infra/installation does not set. One exclusive scope kind/, so Forgejo keeps one of them per issue
# (U29, unverified); the colours are (proposal).
BOARD_LABELS = {"kind/epic": {"color": "#5319e7", "exclusive": True, "description": "An epic of the board a Stream may name"},
                "kind/task": {"color": "#0075ca", "exclusive": True, "description": "A task of the board a Stream may name"}}
NAME = re.compile(r"^[a-z][a-z0-9-]{1,38}$")
TASK, AGENT = "t-1107-forgejo-bau", "forgejo-bau"
TOKEN = re.compile(r"^[0-9a-f]{40}$")
MARKE = "Keycloak group "  # the description of every team this bootstrap makes
CONTROLLER_LABEL = "app.kubernetes.io/name=workspace-controller"
VERIFY_TIMEOUT = 15.0
VERIFY_POLL = 0.5
LOG_TAIL = 200
RFC3339 = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:\d{2})$")
LOG_TS = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2}))\s+(.*)$")
WEBHOOK_AUTH_RE = re.compile(r"\bwebhook_authenticated\b")
WEBHOOK_REJECT_RE = re.compile(r"\bwebhook_hmac_rejected\b")
SUBPROC_TIMEOUT = 30


class Fehler(Exception):
    pass


class Eingabefehler(Fehler):
    pass


def _kubectl_verb(args):
    """Best-effort kubectl subcommand name for error messages (skips leading -n <ns> / --flag value)."""
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-n", "--namespace", "--context"):
            i += 2
            continue
        if a.startswith("-"):
            i += 1
            continue
        return a
    return args[0] if args else "command"


def _parse_rfc3339(ts):
    """Parse an RFC3339/RFC3339Nano timestamp into (UTC datetime at second precision, nanoseconds int), or None."""
    if not isinstance(ts, str):
        return None
    m = RFC3339.fullmatch(ts.strip())
    if not m:
        return None
    base, frac, tz = m.groups()
    dt = datetime.datetime.fromisoformat(base + ("+00:00" if tz == "Z" else tz)).astimezone(datetime.timezone.utc)
    ns = int((frac or "0")[:9].ljust(9, "0"))
    return dt, ns


def _rfc3339_floor_second(ts):
    """Floor an RFC3339Nano timestamp to whole-second UTC RFC3339 for kubectl --since-time (metav1.Time)."""
    parsed = _parse_rfc3339(ts)
    if parsed is None:
        return None
    return parsed[0].strftime("%Y-%m-%dT%H:%M:%SZ")


def _secret_data_mtime(secret_obj):
    """Last modification time of Secret.data from managedFields (fallback: creationTimestamp), or None."""
    meta = secret_obj.get("metadata") or {}
    times = []
    for entry in meta.get("managedFields") or []:
        if not isinstance(entry, dict):
            continue
        fields = entry.get("fieldsV1") or {}
        if isinstance(fields, dict) and "f:data" in fields:
            t = _parse_rfc3339(entry.get("time"))
            if t is not None:
                times.append(t)
    if times:
        return max(times)
    return _parse_rfc3339(meta.get("creationTimestamp"))


def _pod_ready_info(pod):
    """Return (pod_name, log_containers, started_at_list) if Running and Ready, else None."""
    meta = pod.get("metadata") or {}
    status = pod.get("status") or {}
    if meta.get("deletionTimestamp") or status.get("phase") != "Running":
        return None
    if not any(isinstance(c, dict) and c.get("type") == "Ready" and c.get("status") == "True"
               for c in status.get("conditions") or []):
        return None
    name = meta.get("name")
    containers = [c["name"] for c in (pod.get("spec") or {}).get("containers") or [] if isinstance(c, dict) and c.get("name")]
    if not name or not containers:
        return None
    statuses = {s["name"]: s for s in status.get("containerStatuses") or [] if isinstance(s, dict) and s.get("name")}
    started = {}
    for cname in containers:
        st = statuses.get(cname)
        if not st or not st.get("ready"):
            return None
        ts = _parse_rfc3339(((st.get("state") or {}).get("running") or {}).get("startedAt"))
        if ts is None:
            return None
        started[cname] = ts
    if "workspace-controller" in started:
        return name, ["workspace-controller"], [started["workspace-controller"]]
    return name, containers, list(started.values())


def _log_timestamp(line):
    m = LOG_TS.match(line)
    return m.group(1) if m else None


def _new_log_lines(before, after):
    """Lines in after strictly following the before snapshot of one container; fails closed if untimestamped anchor is lost."""
    if not before:
        return list(after)
    # Match a short suffix first to stay exact if identical lines appear; fall back to the final anchor line.
    for width in (min(len(before), 3), 1):
        suffix = before[-width:]
        for i in range(len(after) - width, -1, -1):
            if after[i:i + width] == suffix:
                return list(after[i + width:])
    anchor = before[-1]
    anchor_ts = _log_timestamp(anchor)
    anchor_parsed = _parse_rfc3339(anchor_ts) if anchor_ts else None
    if anchor_parsed is not None:
        out = []
        for line in after:
            ts = _log_timestamp(line)
            parsed = _parse_rfc3339(ts) if ts else None
            if parsed is not None and parsed > anchor_parsed:
                out.append(line)
        return out
    if after[:len(before)] == before:
        return list(after[len(before):])
    raise Fehler("controller log anchor lost; cannot isolate new webhook delivery")


def _classify_rejection(text):
    """Fail-closed whitelist: only explicit webhook-signature-invalid counts as 'rejected'."""
    low = text.lower()
    if "webhook-signature-invalid" in low:
        return "rejected"
    if "webhook-signature-missing" in low:
        return "rejected-missing"
    if "webhook-signature-malformed" in low:
        return "rejected-malformed"
    if "webhook-secret-unavailable" in low:
        return "rejected-unavailable"
    return "rejected-other"


def _parse_webhook_event(line):
    """Extract webhook auth outcome from one workspace-controller log line, or None.

    Real workspace-controller emits flattened tracing-subscriber JSON with fields:
      - event: "webhook_authenticated", secret_slot: "current"
      - event: "webhook_hmac_rejected", error_code: "webhook-signature-invalid" | "webhook-signature-missing" | ...
    Decision 17 has a single webhook key with no second slot: any webhook_authenticated entry whose secret_slot is not
    strictly "current" returns "authenticated-<slot>" and is treated as a mismatch.
    """
    m = LOG_TS.match(line)
    body = m.group(2) if m else line
    body = re.sub(r"^\[[^\]]+\]\s+", "", body.strip())
    try:
        obj = json.loads(body)
    except ValueError:
        obj = None
    if isinstance(obj, dict):
        fields = obj.get("fields") if isinstance(obj.get("fields"), dict) else {}
        events = [obj.get("event"), fields.get("event")]
        messages = [obj.get("message"), fields.get("message")]
        if "webhook_authenticated" in events or any(isinstance(x, str) and WEBHOOK_AUTH_RE.search(x) for x in messages):
            slot = next((d.get(k) for d in (obj, fields) for k in ("secret_slot", "slot") if isinstance(d.get(k), str)), None)
            if slot != "current":
                return f"authenticated-{slot or 'unknown'}"
            return "authenticated"
        if "webhook_hmac_rejected" in events or any(isinstance(x, str) and WEBHOOK_REJECT_RE.search(x) for x in messages):
            details = [d.get(k) for d in (obj, fields) for k in ("error_code", "reason", "error", "message", "detail")
                       if isinstance(d.get(k), str)]
            return _classify_rejection(" ".join(details))
        return None
    if WEBHOOK_AUTH_RE.search(body):
        m_slot = re.search(r'\b(?:secret_slot|slot)\s*[=:]\s*"?([A-Za-z0-9_-]+)"?', body)
        slot = m_slot.group(1) if m_slot else "unknown"
        return "authenticated" if slot == "current" else f"authenticated-{slot}"
    if WEBHOOK_REJECT_RE.search(body):
        return _classify_rejection(body)
    return None


def installation(name):
    """The spec of a standalone installation of infra/installationen (no wiederaufbauVon), or None."""
    pfad = HERE.parent / "installationen" / f"{name}.yaml"
    if not isinstance(name, str) or not NAME.fullmatch(name) or not pfad.is_file():
        return None
    spec = installationen.parse_yaml(pfad.read_text(encoding="utf-8"))["spec"]
    return None if "wiederaufbauVon" in spec else spec


def gleich(cur, want):
    """The rule holds every declared field; a list counts as a set of names and null as empty."""
    return all(sorted(cur.get(k) or []) == sorted(v) if isinstance(v, list) else cur.get(k) == v for k, v in want.items())


def schicht_eingabe(name, spec):
    """The layer's declaration repository from the manifest (docs/SPEC.md 4.8); its fields are linted by installation.schema.json."""
    git, controller = spec["git"], spec["workspaces"]["controller"]
    org, _, repo = git["declarationRepo"].partition("/")
    probe = (spec.get("identity") or {}).get("probeUser")
    probe_user = None
    if isinstance(probe, dict) and spec.get("lebensdauer") != "dauerhaft" and "/forgejo" in (probe.get("groups") or []):
        probe_name = probe.get("name")
        if not isinstance(probe_name, str) or not NAME.fullmatch(probe_name) or probe_name in (SCHICHT_LESER, SCHICHT_CONTROLLER, SCHICHT_KERN, "bau-admin", org):
            raise Eingabefehler(f"invalid spec.identity.probeUser.name: {probe_name!r}")
        probe_user = probe_name
    konten = {
        # Read-only, this repository only; the container is argocd/<SCHICHT_LESER> of infra/external-secrets.
        SCHICHT_LESER: {"recht": "read", "scopes": ["read:repository"],
                        "ablage": {"name": f"fabrik/{spec['factory']}/{name}/argocd/{SCHICHT_LESER}"}},
        # Controller Git API account (decision 18): Forgejo 15.0.11 POST /repos/{o}/{r}/statuses/{sha} requires
        # repo write permission (reqRepoWriter(unit.TypeCode)) and scope write:repository (which implies read:repository);
        # branch protection on main blocks direct push and restricts merge to SCHICHT_TEAM.
        # write:issue (which implies read:issue, just as write:repository implies read:repository — Forgejo's
        # AccessTokenScope.Normalize() drops read:<category> whenever write:<category> is present): lets the controller
        # read each Stream's board item (layer SPEC.md B7) and post idempotent epic budget warning/suspension comments (#118).
        SCHICHT_CONTROLLER: {"recht": "write", "scopes": ["write:repository", "write:issue"],
                             "ablage": {"name": f"fabrik/{spec['factory']}/{name}/{controller['namespace']}/git-token"}},
    }
    if spec.get("core") is not None:
        # Read-only kernel Git account (SPEC 4.11, Issue #13): allows nexus-kernel-node to read the private declaration
        # repository for code-kind gates without ever gaining write access; container is core/forge-token.
        konten[SCHICHT_KERN] = {"recht": "read", "scopes": ["read:repository"],
                                "ablage": {"name": f"fabrik/{spec['factory']}/{name}/core/forge-token"}}
    return {"installation": name, "factory": spec["factory"], "organisation": org, "repository": repo, "status": f"{git['statusContext']}/check",
            "webhook": WEBHOOK.format(namespace=controller["namespace"]),
            "controller_namespace": controller["namespace"],
            "webhook_secret_name": controller["webhookSecretName"],
            "hmac": f"fabrik/{spec['factory']}/{name}/{controller['namespace']}/{controller['webhookSecretName']}",
            "probe_user": probe_user,
            "konten": konten}


class Forgejo:
    """REST client; the TLS name is checked against the cluster name while the socket goes to the port-forward."""

    def __init__(self, token, ca_pem, connect):
        self.token, self.connect = token, connect
        self.ctx = ssl.create_default_context(cadata=ca_pem)

    def request(self, method, path, body=None, token=None):
        outer = self

        class Verbindung(http.client.HTTPSConnection):
            def connect(self):
                sock = socket.create_connection(outer.connect, 30)
                self.sock = outer.ctx.wrap_socket(sock, server_hostname=HOST)

        conn = Verbindung(HOST, PORT, timeout=30)
        try:
            conn.request(method, "/api/v1" + path, json.dumps(body) if body is not None else None,
                         {"Authorization": "token " + (token or self.token), "Accept": "application/json", "Content-Type": "application/json"})
            r = conn.getresponse()
            raw = r.read()
            if not raw:
                return r.status, None
            try:
                return r.status, json.loads(raw)
            except ValueError:
                if r.status in (200, 201, 204):
                    raise Fehler(f"{method} {path} returned non-JSON response (status {r.status})") from None
                return r.status, None
        finally:
            conn.close()


class Kube:
    """Cluster and Secrets Manager access of the machine this runs on; secrets only cross stdin and return values."""

    def __init__(self, installation):
        self.installation = installation

    def kubectl(self, *args):
        verb = _kubectl_verb(args)
        try:
            r = subprocess.run(["kubectl", "--context", self.installation, *args],
                               capture_output=True, text=True, timeout=SUBPROC_TIMEOUT)
        except subprocess.TimeoutExpired:
            raise Fehler(f"kubectl {verb} timed out") from None
        if r.returncode:
            raise Fehler(f"kubectl {verb} failed")
        return r.stdout

    def secret(self, ns, name, key):
        out = self.kubectl("-n", ns, "get", "secret", name, "-o", "jsonpath={.data." + key.replace(".", "\\.") + "}")
        return base64.b64decode(out).decode().strip()

    def sm(self, verb, name, eingabe=None):
        """One Secrets Manager call with the caller's AWS profile; the answer is returned, never printed."""
        tail = ["--secret-string", "file:///dev/stdin"] if eingabe is not None else []
        try:
            return subprocess.run(["aws", "secretsmanager", verb, "--region", installation(self.installation)["region"], "--secret-id", name, *tail],
                                  input=eingabe, capture_output=True, text=True, timeout=SUBPROC_TIMEOUT)
        except subprocess.TimeoutExpired:
            raise Fehler(f"secretsmanager {verb} timed out") from None

    def sm_stufen(self, name):
        """Version stages of a container from describe-secret (metadata only); None while infra/external-secrets has not made it."""
        r = self.sm("describe-secret", name)
        if r.returncode:
            if "ResourceNotFoundException" in r.stderr:
                return None
            raise Fehler("secretsmanager describe-secret failed")
        try:
            return json.loads(r.stdout or "{}").get("VersionIdsToStages") or {}
        except ValueError:
            raise Fehler("secretsmanager describe-secret returned invalid JSON") from None

    def ablage_bereit(self, a):
        return self.sm_stufen(a["name"]) is not None

    def ablage_da(self, a):
        return any("AWSCURRENT" in s for s in (self.sm_stufen(a["name"]) or {}).values())

    def wert(self, a):
        """The current value of a container, or None; it stays in memory and is never printed."""
        r = self.sm("get-secret-value", a["name"])
        if r.returncode:
            return None
        try:
            antwort = json.loads(r.stdout)
            return (antwort["SecretString"] if "SecretString" in antwort else base64.b64decode(antwort["SecretBinary"]).decode()).strip()
        except (KeyError, ValueError, TypeError):
            raise Fehler("secretsmanager get-secret-value returned unreadable JSON") from None

    def ablegen(self, a, wert):
        """The token travels on stdin only; the container and its key belong to infra/external-secrets."""
        if self.sm("put-secret-value", a["name"], eingabe=wert).returncode:
            raise Fehler("secretsmanager put-secret-value failed")

    def token_ausstellen(self, konto, scopes):
        # Basic auth is off in the chart, so the token API is unusable; Forgejo's CLI in its pod issues the token.
        # A fresh name per issue: Forgejo refuses a used name, and a token whose write failed stays valid under its name.
        name = f"{konto}-{secrets.token_hex(4)}"
        print(f"issued: token {name} of {konto}")
        return self.kubectl("-n", "zentrale", "exec", "deploy/forgejo", "-c", "forgejo", "--", "/app/gitea/forgejo-cli", "--config", "/etc/forgejo/app.ini",
                            "admin", "user", "generate-access-token", "--username", konto, "--token-name", name, "--scopes", ",".join(scopes), "--raw").strip()

    def controller_deployed(self, ns):
        """True if Deployment/workspace-controller exists in ns (distinguishes A5.2 pre-deploy from replicas=0/evicted)."""
        out = self.kubectl("-n", ns, "get", "deployment", "workspace-controller", "--ignore-not-found", "-o", "name")
        return bool(out.strip())

    def controller_pods(self, ns):
        """List workspace-controller pods in ns as Kubernetes Pod dicts (read-only)."""
        out = self.kubectl("-n", ns, "get", "pods", "-l", CONTROLLER_LABEL, "-o", "json")
        try:
            return json.loads(out or "{}").get("items") or []
        except ValueError:
            raise Fehler(f"kubectl get pods in {ns} returned invalid JSON") from None

    def controller_webhook_secret(self, ns, name):
        """Return (current_key, data_mtime) of Secret ns/name; key stays in memory and is never printed."""
        out = self.kubectl("-n", ns, "get", "secret", name, "-o", "json")
        try:
            obj = json.loads(out or "{}")
        except ValueError:
            raise Fehler(f"secret {ns}/{name} returned invalid JSON") from None
        data = obj.get("data") or {}
        raw = data.get("current")
        if not isinstance(raw, str) or not raw:
            raise Fehler(f"secret {ns}/{name} has no data.current")
        try:
            key = base64.b64decode(raw).decode().strip()
        except (ValueError, UnicodeDecodeError):
            raise Fehler(f"secret {ns}/{name} data.current is unreadable") from None
        if not key:
            raise Fehler(f"secret {ns}/{name} has an empty data.current")
        return key, _secret_data_mtime(obj)

    def container_logs(self, ns, pod, container, tail=LOG_TAIL, since_time=None):
        """Read timestamped log lines for one container of pod (read-only)."""
        args = ["-n", ns, "logs", pod, "-c", container, "--timestamps=true"]
        if since_time:
            args.append(f"--since-time={since_time}")
        else:
            args.append(f"--tail={tail}")
        return self.kubectl(*args).splitlines()


class Bootstrap:
    def __init__(self, e, api, umgebung, dry, rotate=False):
        self.e, self.api, self.umg, self.dry, self.rotate = e, api, umgebung, dry, rotate
        self.org, self.repo = e["organisation"], e["repository"]
        self.offen, self.geloescht, self.schluessel = [], set(), None
        self.zustand, self.zustand_geprueft = None, False

    def lies(self, path):
        status, data = self.api.request("GET", path)
        if status == 404:
            return None
        if status != 200:
            raise Fehler(f"GET {path} -> {status}")
        return data

    def liste(self, path):
        out = []
        for page in range(1, 101):
            data = self.lies(f"{path}?limit=50&page={page}") or []
            out += data
            if len(data) < 50:
                break
        return out

    def schreibe(self, method, path, body=None):
        print(("plan: " if self.dry else "") + f"{method} {path}")
        if self.dry:
            return
        status, _ = self.api.request(method, path, body)
        if status not in (200, 201, 204):  # the response body is dropped: it may echo what was sent
            raise Fehler(f"{method} {path} -> {status}")

    def organisation(self):
        o = self.lies(f"/orgs/{self.org}")
        if o is None:
            self.schreibe("POST", "/orgs", {"username": self.org, "full_name": self.org, "visibility": "private"})
        elif o.get("visibility") != "private":
            self.schreibe("PATCH", f"/orgs/{self.org}", {"visibility": "private"})

    def schutz(self, want):
        path = f"/repos/{self.org}/{self.repo}/branch_protections"
        cur = self.lies(f"{path}/{BRANCH}")
        if cur is None:
            self.schreibe("POST", path, want)
        elif not gleich(cur, want):
            self.schreibe("PATCH", f"{path}/{BRANCH}", want)
        else:
            return
        if not self.dry:  # a field Forgejo ignores must not leave main open unnoticed
            cur = self.lies(f"{path}/{BRANCH}") or {}
            bad = sorted(k for k, v in want.items() if not gleich(cur, {k: v}))
            if bad:
                raise Fehler("protection of main not as requested: " + ", ".join(bad))

    def team_repository(self, name, cur, repo):
        """Exactly one repository at a team; by name, so the dry run shows the path the run writes."""
        have = set() if cur is None else {r["full_name"] for r in self.liste(f"/teams/{cur['id']}/repos")}
        if repo not in have:
            self.schreibe("PUT", f"/repos/{repo}/teams/{name}")
        for other in sorted(have - {repo}):
            self.schreibe("DELETE", f"/repos/{other}/teams/{name}")

    def konto_pruefen(self, name, u):
        if u.get("is_admin"):
            raise Fehler(f"technical account {name} must not be an admin")
        if self.liste(f"/users/{name}/repos") or self.liste(f"/users/{name}/orgs"):
            raise Fehler(f"technical account {name} owns a repository or belongs to an organisation; nothing deleted")

    def konto_anlegen(self, name, email=None):
        # The password is random, unused (local sign-in is off) and kept nowhere.
        self.schreibe("POST", "/admin/users", {"username": name, "email": email or f"{name}@fabrik.invalid", "password": secrets.token_urlsafe(32),
                                               "must_change_password": False, "visibility": "private", "send_notify": False})
        u = None if self.dry else self.lies(f"/users/{name}")
        if u is not None:
            if type(u.get("id")) is not int or u["id"] < 1:
                raise Fehler(f"account {name} has no valid id")
            print(f"account {name} id={u['id']}")
        return u

    def probe_benutzer(self, team):
        """Headless probe account (spec.identity.probeUser with /forgejo in a throw-away installation): non-admin Forgejo user
        in team deklaration so headless probes can open and merge declaration pull requests without a browser login."""
        probe = self.e.get("probe_user")
        if not probe:
            return
        u = self.lies(f"/users/{probe}")
        if u is None:
            self.konto_anlegen(probe, email=f"{probe}@example.invalid")
        elif u.get("is_admin"):
            raise Fehler(f"probe user {probe} must not be an admin")
        if team is None:
            if not self.dry:
                raise Fehler(f"team {SCHICHT_TEAM} not found for probe user {probe}")
            self.schreibe("PUT", f"/teams/{SCHICHT_TEAM}/members/{probe}")
            return
        if self.lies(f"/teams/{team['id']}/members/{probe}") is None:
            self.schreibe("PUT", f"/teams/{team['id']}/members/{probe}")

    def konten(self):
        repo = f"{self.org}/{self.repo}"
        for name, k in self.e["konten"].items():
            u = None if self.dry and name in self.geloescht else self.lies(f"/users/{name}")
            besteht = u is not None
            if u is None:
                u = self.konto_anlegen(name)
            elif u.get("is_admin"):
                raise Fehler(f"technical account {name} must not be an admin")
            else:
                if type(u.get("id")) is not int or u["id"] < 1:
                    raise Fehler(f"account {name} has no valid id")
                print(f"account {name} id={u['id']}")
            perm = self.lies(f"/repos/{repo}/collaborators/{name}/permission")
            if (perm or {}).get("permission") != k["recht"]:
                self.schreibe("PUT", f"/repos/{repo}/collaborators/{name}", {"permission": k["recht"]})
            self.token(name, k, besteht=besteht, u=u, repo=repo)

    def token(self, name, k, besteht=False, u=None, repo=None):
        a = k["ablage"]
        if self.umg.ablage_da(a) and not self.rotate and self.gilt(name, a, k["scopes"]):
            return
        if not self.umg.ablage_bereit(a):  # a token without a place to go would be lost, it is shown only once
            self.offen.append(name)
            print(f"open: {name}: ablage not ready, no token issued; run again when it exists")
            return
        if besteht:
            # Forgejo 15 deletes individual tokens only with basic auth, which is off (ENABLE_BASIC_AUTHENTICATION = false).
            # Recreate the technical account before issuing a replacement token so stale or orphaned tokens never accumulate.
            self.konto_pruefen(name, u)
            self.schreibe("DELETE", f"/admin/users/{name}")
            self.konto_anlegen(name)
            self.schreibe("PUT", f"/repos/{repo}/collaborators/{name}", {"permission": k["recht"]})
        print(("plan: " if self.dry else "") + f"token for {name} -> secretsmanager")
        if self.dry:
            return
        wert = self.umg.token_ausstellen(name, k["scopes"])
        if not TOKEN.fullmatch(wert):
            raise Fehler(f"no token issued for {name}")
        try:
            self.umg.ablegen(a, wert)
        except Fehler as err:
            raise Fehler(f"{err}; open: the token of {name} named in the output is valid in Forgejo and stored nowhere, revoke it there")

    def gilt(self, name, a, scopes):
        """The stored token reads the declaration repository with the scopes it carries (Forgejo 15 refuses GET /user for
        repository-scoped tokens without read:user) and carries exactly the declared scopes. It fails after an account deletion,
        a token revocation or a change of the declared scopes, so a plain rerun recreates that account alone and issues a single
        working token."""
        wert = self.umg.wert(a)
        if not wert:
            return False
        status, repo = self.api.request("GET", f"/repos/{self.org}/{self.repo}", token=wert)
        if status != 200 or not isinstance(repo, dict):
            return False
        # Forgejo 15 lists an account's tokens to an admin without basic auth (GET /users/{username}/tokens, reqSelfOrAdmin),
        # each with its last eight characters and its scopes; the value itself is never returned.
        token = [x for x in self.liste(f"/users/{name}/tokens") if x.get("token_last_eight") == wert[-8:]]
        gleich_ = len(token) == 1 and sorted(token[0].get("scopes") or []) == sorted(scopes)
        if not gleich_:
            print(f"token of {name}: scopes differ from {','.join(sorted(scopes))}; the account is made again with a new token")
        return gleich_

    def vorpruefung(self):
        """--rotate checks everything it needs before writing anything: every Secrets Manager container exists, no technical
        account is an admin or owns a repository/organisation, the webhook key is readable, and any running controller holds
        the new key as current in Ready pods started strictly after the Secret update."""
        for name, k in self.e["konten"].items():
            if not self.dry and not self.umg.ablage_bereit(k["ablage"]):
                raise Fehler(f"{k['ablage']['name']}: no container in Secrets Manager for the token of {name}; apply infra/external-secrets first")
        for name in self.e["konten"]:
            u = self.lies(f"/users/{name}")
            if u is None:
                continue
            self.konto_pruefen(name, u)
            self.geloescht.add(name)
        if not self.dry:
            self.schluessel = self.lies_schluessel()
            self.zustand = self.controller_zustand(self.schluessel)
            self.zustand_geprueft = True

    def schicht(self):
        """The declaration repository of the workspace layer (docs/SPEC.md 4.8). A second run changes nothing."""
        e, repo = self.e, f"{self.org}/{self.repo}"
        if self.rotate:
            # Verify every rotation precondition (including synced & restarted controller) BEFORE any write.
            self.vorpruefung()
        self.organisation()
        r = self.lies(f"/repos/{repo}")
        if r is None:
            self.schreibe("POST", f"/orgs/{self.org}/repos", {"name": self.repo, "private": True, "default_branch": BRANCH,
                                                              "description": "Declarations of the installation"})
            r = {"private": True}
        # Merge commits and squash merges only: a first-parent commit's committer time is then its merge's, which the cost
        # ledger reads as the hour a board reference starts (docs/SPEC.md 6.12, layer SPEC.md B8).
        want = {"private": True, "has_issues": True, **MERGE}
        if any(r.get(k) != v for k, v in want.items()):
            self.schreibe("PATCH", f"/repos/{repo}", {k: v for k, v in want.items() if r.get(k) != v})
        # Seed, then lock: the first commit is the layer's empty tombstones.yaml, written while main has no rule yet.
        if self.lies(f"/repos/{repo}/branches/{BRANCH}") is None:
            self.schreibe("POST", f"/repos/{repo}/contents/tombstones.yaml", {
                "message": f"chore: first state of {repo}\n\nTask: {e['factory']}/{TASK}\nAgent: {AGENT}\n",
                "content": base64.b64encode(TOMBSTONES).decode()})
        self.board_labels(repo)
        # Team before branch protection: Forgejo drops a merge-whitelist team that does not exist yet on the repository.
        self.schicht_team(repo)
        # Nobody pushes to main, admins included; only SCHICHT_TEAM may merge pull requests (blocking SCHICHT_CONTROLLER
        # despite its write collaborator permission). The controller's status is required once main holds installation.yaml:
        # before that no controller runs to write it, so the first pull request (installation.yaml) merges by review alone and
        # the next run of this step adds the requirement (tools/ausrollen/ausserhalb-iac.md, A5.2).
        installiert = self.lies(f"/repos/{repo}/contents/installation.yaml?ref={BRANCH}") is not None
        self.schutz({"rule_name": BRANCH, "enable_push": False, "enable_push_whitelist": False,
                     "push_whitelist_usernames": [], "push_whitelist_teams": [], "apply_to_admins": True,
                     "enable_merge_whitelist": True, "merge_whitelist_usernames": [], "merge_whitelist_teams": [SCHICHT_TEAM],
                     "enable_status_check": installiert, "status_check_contexts": [e["status"]] if installiert else []})
        # Technical accounts (Argo CD reader and controller Git status writer): each token lands in its container from
        # infra/external-secrets; the host chart and release zentrale project them as Secrets without OpenTofu holding a value.
        if self.rotate:
            # Rotate and positively prove the webhook BEFORE deleting technical accounts: a failed webhook
            # replacement rolls back cleanly without revoking live tokens for Argo CD, controller, or kernel.
            self.schicht_hook(repo)
            # Forgejo deletes a token only with basic auth, which is off (routers/api/v1/api.go, /users/{username}/tokens/{id});
            # deleting the account takes all of its tokens, and konten() makes it again with one new token.
            for name in sorted(self.geloescht):
                self.schreibe("DELETE", f"/admin/users/{name}")
            self.konten()
        else:
            for name, k in e["konten"].items():
                if not self.dry and not self.umg.ablage_bereit(k["ablage"]):
                    raise Fehler(f"{k['ablage']['name']}: no container in Secrets Manager for the token of {name}; apply infra/external-secrets first")
            self.konten()
            self.schicht_hook(repo)

    def board_labels(self, repo):
        """The two labels of the board on the declaration repository; other labels are left alone."""
        have = {x["name"]: x for x in self.liste(f"/repos/{repo}/labels")}
        for name, want in BOARD_LABELS.items():
            cur = have.get(name)
            if cur is None:
                self.schreibe("POST", f"/repos/{repo}/labels", {"name": name, **want})
            # Forgejo answers the colour without its leading # (unverified on 15.0.11).
            elif any(str(cur.get(k)).lower().lstrip("#") != str(v).lower().lstrip("#") for k, v in want.items()):
                self.schreibe("PATCH", f"/repos/{repo}/labels/{cur['id']}", want)

    def schicht_team(self, repo):
        """The team the Forgejo login maps the Keycloak group /forgejo to (templates/forgejo.yaml of infra/zentrale): write on
        code, pull requests and issues of the declaration repository and nothing else, so the people who change Streams read and
        make the board items their Streams name. Other teams of the organisation are left alone."""
        name = SCHICHT_TEAM
        body = {"name": name, "description": MARKE + "/forgejo", "permission": "write", "includes_all_repositories": False,
                "can_create_org_repo": False, "units_map": {"repo.code": "write", "repo.pulls": "write", "repo.issues": "write"}}
        cur = {x["name"]: x for x in self.liste(f"/orgs/{self.org}/teams")}.get(name)
        if cur is None:
            self.schreibe("POST", f"/orgs/{self.org}/teams", body)
            cur = None if self.dry else {x["name"]: x for x in self.liste(f"/orgs/{self.org}/teams")}.get(name)
        elif any(cur.get(k) != body[k] for k in ("permission", "includes_all_repositories", "units_map")):
            self.schreibe("PATCH", f"/teams/{cur['id']}", body)
        self.team_repository(name, cur, repo)
        self.probe_benutzer(cur)

    def controller_zustand(self, geheim):
        """Inspect running workspace-controller pods and require them to hold geheim as current, or return None if not deployed.

        Decision 17 has a single webhook key with no second slot; B3.7 uses one positive proof order:
          1. ESO force-syncs Secret/<webhookSecretName> to the new key.
          2. deploy/workspace-controller rolls out so every Ready pod starts strictly after Secret.data's mtime.
          3. bootstrap.py --rotate replaces the hook and proves webhook_authenticated with secret_slot: current.
        If Secret/<webhookSecretName> still holds an older key or any Ready pod started at/before Secret.data's mtime,
        fail closed before writing anything and print the two commands to run first.
        """
        ns, sec_name, inst = self.e["controller_namespace"], self.e["webhook_secret_name"], self.e["installation"]
        live_pods = [p for p in self.umg.controller_pods(ns)
                     if (p.get("status") or {}).get("phase") not in ("Succeeded", "Failed")]
        if not live_pods:
            if self.umg.controller_deployed(ns):
                raise Fehler(f"deployment workspace-controller in {ns} has no running pods; cannot verify webhook delivery")
            return None
        if any((p.get("metadata") or {}).get("deletionTimestamp") for p in live_pods):
            raise Fehler(f"workspace-controller rollout in progress in {ns}; retry once all pods are Ready")
        ready_pods = []
        for pod in live_pods:
            info = _pod_ready_info(pod)
            if info is None:
                raise Fehler(f"workspace-controller pod in {ns} is not Ready; cannot verify webhook delivery")
            ready_pods.append(info)
        sync_cmd = (
            f"kubectl --context {inst} -n {ns} annotate externalsecret {sec_name} "
            f'external-secrets.io/force-sync="$(date +%s)" --overwrite'
        )
        restart_cmd = (
            f"kubectl --context {inst} -n {ns} rollout restart deploy/workspace-controller && "
            f"kubectl --context {inst} -n {ns} rollout status deploy/workspace-controller --timeout=300s"
        )
        k8s_key, secret_mtime = self.umg.controller_webhook_secret(ns, sec_name)
        if not hmac.compare_digest(k8s_key, geheim):
            raise Fehler(
                f"secret {ns}/{sec_name} still holds an older key; sync it and restart workspace-controller first, "
                f"then rerun: (1) {sync_cmd}  (2) {restart_cmd}"
            )
        if secret_mtime is None:
            raise Fehler(f"secret {ns}/{sec_name} has no modification timestamp; cannot determine controller key state")
        all_starts = [t for _, _, starts in ready_pods for t in starts]
        if all(t > secret_mtime for t in all_starts):
            return ready_pods
        raise Fehler(
            f"secret {ns}/{sec_name} was updated at or after workspace-controller started; ensure it is synced and "
            f"restart workspace-controller first, then rerun: (1) {sync_cmd}  (2) {restart_cmd}"
        )

    def _hook_passt(self, cur, want, events):
        def event_match(ev, have):
            if ev == "pull_request":
                return any(x == "pull_request" or (x.startswith("pull_request_") and not x.startswith("pull_request_review")) for x in have)
            return any(x == ev or x.startswith(f"{ev}_") for x in have)

        have_events = cur.get("events") or []
        return (
            all(cur.get(k) == v for k, v in want.items())
            and (cur.get("config") or {}).get("url") == self.e["webhook"]
            and (cur.get("config") or {}).get("content_type") == "json"
            and all(event_match(ev, have_events) for ev in events)
        )

    def hook_pruefen(self, repo, hook_id, want, events, zustand, skip_reason=None):
        """Verify Forgejo persisted the hook and prove webhook_authenticated (secret_slot: current) against workspace-controller."""
        path = f"/repos/{repo}/hooks/{hook_id}"
        cur = self.lies(path)
        if cur is None or not self._hook_passt(cur, want, events):
            raise Fehler(f"webhook {hook_id} not persisted as requested")
        if zustand is None:
            reason = skip_reason or f"workspace-controller not deployed in {self.e['controller_namespace']}"
            print(f"webhook {hook_id}: {reason}, delivery proof skipped")
            return
        ready_pods = zustand
        ns = self.e["controller_namespace"]
        # Snapshot every controller container's log tail before triggering the test delivery so prior deliveries never match.
        vorher = {}
        for pod_name, containers, _ in ready_pods:
            for c in containers:
                lines = self.umg.container_logs(ns, pod_name, c, tail=LOG_TAIL)
                ts = _log_timestamp(lines[-1]) if lines else None
                vorher[(pod_name, c)] = (lines, _rfc3339_floor_second(ts) if ts else None)
        test_path = f"{path}/tests"
        print(f"POST {test_path}")
        status, _ = self.api.request("POST", test_path)
        if status != 204:
            raise Fehler(f"POST {test_path} -> {status}")
        deadline = time.monotonic() + VERIFY_TIMEOUT
        seen = []
        last_log_err = None
        while True:
            seen = []
            for (pod_name, c), (before_lines, since_sec) in vorher.items():
                try:
                    after_lines = self.umg.container_logs(ns, pod_name, c, tail=LOG_TAIL, since_time=since_sec)
                except Fehler as err:
                    last_log_err = err
                    continue
                for line in _new_log_lines(before_lines, after_lines):
                    ev = _parse_webhook_event(line)
                    if ev is not None:
                        seen.append(ev)
            if seen:
                break
            if time.monotonic() >= deadline:
                extra = f" (last log read error: {last_log_err})" if last_log_err is not None else ""
                raise Fehler(f"webhook {hook_id} test delivery not observed in {ns} workspace-controller logs within {int(VERIFY_TIMEOUT)}s{extra}")
            time.sleep(VERIFY_POLL)
        if any(ev != "authenticated" for ev in seen):
            raise Fehler(f"webhook {hook_id} test delivery mismatch: expected authenticated (secret_slot: current), observed {', '.join(sorted(set(seen)))}")
        print(f"webhook {hook_id} verified: delivery accepted by controller (secret_slot: current)")

    def schicht_hook(self, repo):
        e, path = self.e, f"/repos/{repo}/hooks"
        want = {"type": "forgejo", "active": True, "branch_filter": "*"}
        # The events of the layer's own harness; Forgejo answers pull_request as the family pull_request_* on a read.
        events = ["pull_request", "pull_request_review", "push"]
        alt = [h for h in self.liste(path) if (h.get("config") or {}).get("url") == e["webhook"]]
        if len(alt) == 1 and self._hook_passt(alt[0], want, events) and not self.rotate:
            return
        # Forgejo 15.0.11 PATCH /repos/{o}/{r}/hooks/{id} (routers/api/v1/utils/hook.go editHook) silently ignores
        # config.secret and leaves the stored key unchanged, while POST (addHook) sets Secret and allows multiple hooks
        # for the same URL. Always create the new hook first, prove it when replacing or rotating, then delete old hook(s).
        # On a plain run with no existing hook, there is nothing to protect: create it without requiring controller proof.
        need_proof = self.rotate or bool(alt)
        if self.dry:
            self.schreibe("POST", path)
            if need_proof:
                self.schreibe("POST", f"{path}/<new>/tests")
            for h in alt:
                self.schreibe("DELETE", f"{path}/{h['id']}")
            return
        geheim = self.schluessel or self.lies_schluessel()
        if need_proof:
            zustand = self.zustand if self.zustand_geprueft else self.controller_zustand(geheim)
            skip_reason = None
        else:
            zustand = None
            skip_reason = "no existing hook to replace"
        body = dict(want, events=events, config={"url": e["webhook"], "content_type": "json", "secret": geheim})
        print(f"POST {path}")
        status, data = self.api.request("POST", path, body)
        if status not in (200, 201):
            msg = data.get("message", "") if isinstance(data, dict) and isinstance(data.get("message"), str) else ""
            if (alt and status in (409, 422)) or any(w in msg.lower() for w in ("duplicate", "already exists", "unique")):
                raise Fehler(f"POST {path} -> {status}: refused as duplicate webhook URL; existing hook left untouched")
            raise Fehler(f"POST {path} -> {status}")
        new_id = data.get("id") if isinstance(data, dict) else None
        old_ids = {h.get("id") for h in alt}
        if type(new_id) is not int or new_id < 1 or new_id in old_ids:
            raise Fehler(f"POST {path} returned no valid new hook id")
        try:
            self.hook_pruefen(repo, new_id, want, events, zustand, skip_reason=skip_reason)
        except Exception:
            try:
                print(f"rollback: DELETE {path}/{new_id}")
                rb_status, _ = self.api.request("DELETE", f"{path}/{new_id}")
                if rb_status not in (200, 204, 404):
                    print(f"warning: rollback DELETE {path}/{new_id} -> {rb_status}; duplicate hook may remain, rerun bootstrap.py", file=sys.stderr)
            except Exception as rb_err:
                print(f"warning: rollback DELETE {path}/{new_id} failed ({type(rb_err).__name__}); duplicate hook may remain, rerun bootstrap.py", file=sys.stderr)
            raise
        for h in alt:
            self.schreibe("DELETE", f"{path}/{h['id']}")

    def lies_schluessel(self):
        e = self.e
        r = self.umg.sm("get-secret-value", e["hmac"])
        if r.returncode:
            raise Fehler(f"{e['hmac']}: Secrets Manager answered no value, no webhook; apply infra/external-secrets, then run again")
        # A person writes the entry as a string, a PushSecret as binary; both hold the same JSON document.
        try:
            antwort = json.loads(r.stdout)
            wert = antwort["SecretString"] if "SecretString" in antwort else base64.b64decode(antwort["SecretBinary"]).decode()
            geheim = json.loads(wert)["current"]
            if not isinstance(geheim, str) or not geheim:
                raise ValueError
        except (KeyError, ValueError, TypeError):
            raise Fehler(f"{e['hmac']}: the value is no JSON document with a non-empty key current") from None
        return geheim


def verbindung(text):
    host, _, port = text.rpartition(":")
    if host not in ("127.0.0.1", "localhost", "::1") or not port.isdigit():
        raise Eingabefehler("--connect must be a loopback port-forward")
    return host, int(port)


@contextlib.contextmanager
def weiterleitung(installation):
    """Own port-forward to the Forgejo of installation on a free local port: never the fixed port a person may hold open
    for another installation."""
    starte = subprocess.Popen  # a process, no file: the token never touches a file
    # On SIGTERM or SIGHUP without a handler Python ends without finally and the forward stays.
    vorher = {s: signal.signal(s, lambda *_: sys.exit(1)) for s in (signal.SIGTERM, signal.SIGHUP)}
    prozess = None
    try:
        # stderr joins stdout, so a refusing kubectl names its cause in the first line; it ends with EOF if kubectl exits.
        prozess = starte(["kubectl", "--context", installation, "-n", "zentrale", "port-forward", "service/forgejo", f":{PORT}"],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        zeile = prozess.stdout.readline().strip()
        m = re.match(rf"Forwarding from 127\.0\.0\.1:([0-9]+) -> {PORT}$", zeile)
        if not m:
            raise Fehler(f"kubectl port-forward to the Forgejo of the installation did not start: {zeile[:200]}")
        # kubectl prints a line per connection; a full pipe would stall the forward.
        threading.Thread(target=prozess.stdout.read, daemon=True).start()
        yield "127.0.0.1", int(m.group(1))
    finally:
        if prozess is not None:
            prozess.terminate()
        for s, handler in vorher.items():
            signal.signal(s, handler)


def main(argv=None, umgebung=None, api=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--rotate", action="store_true", help="new tokens and webhook key for the layer's part (docs/SPEC.md 6.8)")
    p.add_argument("--connect")
    p.add_argument("installation")
    a = p.parse_args(argv)
    try:
        spec = installation(a.installation)
        if spec is None or "git" not in spec:
            raise Eingabefehler(f"{a.installation} is no standalone installation of infra/installationen with spec.git")
        try:
            e = schicht_eingabe(a.installation, spec)
        except (KeyError, TypeError, AttributeError) as err:
            raise Eingabefehler(f"manifest unreadable: {type(err).__name__}")
        eigene = not a.connect and api is None
        with weiterleitung(a.installation) if eigene else contextlib.nullcontext(verbindung(a.connect or f"127.0.0.1:{PORT}")) as connect:
            umgebung = umgebung or Kube(a.installation)
            api = api or Forgejo(umgebung.secret(*ADMIN), umgebung.secret(*CA), connect)
            b = Bootstrap(e, api, umgebung, a.dry_run, a.rotate)
            b.schicht()
    except Eingabefehler as err:
        print(f"refused: {err}", file=sys.stderr)
        return 2
    except Fehler as err:
        print(f"failed: {err}", file=sys.stderr)
        return 1
    print("done" + (f"; open: {', '.join(b.offen)}" if b.offen else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
