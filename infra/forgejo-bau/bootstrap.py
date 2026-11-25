#!/usr/bin/env python3
"""Idempotent bootstrap of the layer's part of an installation's Forgejo (docs/SPEC.md 4.8).

    bootstrap.py [--dry-run] [--rotate] [--connect 127.0.0.1:PORT] INSTALLATION

INSTALLATION is a standalone installation of infra/installationen whose manifest has spec.git. Through the Forgejo REST API
it writes the organisation and the private repository of spec.git.declarationRepo with the first commit tombstones.yaml,
the team the Keycloak group /forgejo maps to (and, for a throw-away probe whose spec.identity.probeUser carries /forgejo,
creates that non-admin user in Forgejo and adds it to team deklaration so headless probes can merge pull requests), then the
protection of main (no push; merge restricted to that team; the status <spec.git.statusContext>/check once main holds
installation.yaml), Argo CD's read-only account and the controller's Git status account (write on this repository only, scope
write:repository; decision 18) with their tokens in Secrets Manager, and the webhook for push, pull request and review to the
layer's controller Service (WEBHOOK), signed with the key infra/external-secrets generated in Secrets Manager. A missing
container or an unreadable value there fails the run; a second run changes nothing.
--rotate (docs/SPEC.md 6.8) deletes each technical account with all its tokens, makes it again with one new token in Secrets
Manager, and writes the webhook's key again from Secrets Manager. --dry-run reads, then prints only the writes it would
make (method and path, never a body). It reaches the installation's Forgejo through its own
`kubectl --context INSTALLATION -n zentrale port-forward service/forgejo :8444` on a free local port, closed at the end;
--connect names another loopback forward.
The admin token and the CA come from Kubernetes Secrets at run time, never from a file or an argument (Invariant 3);
no secret value is ever printed. Exit 0 done, 1 Forgejo or cluster failed, 2 input refused.
"""
import argparse
import base64
import contextlib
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
SCHICHT_KERN = "nexus-kernel-git"
NAME = re.compile(r"^[a-z][a-z0-9-]{1,38}$")
TASK, AGENT = "t-1107-forgejo-bau", "forgejo-bau"
TOKEN = re.compile(r"^[0-9a-f]{40}$")
MARKE = "Keycloak group "  # the description of every team this bootstrap makes


class Fehler(Exception):
    pass


class Eingabefehler(Fehler):
    pass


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
        SCHICHT_CONTROLLER: {"recht": "write", "scopes": ["write:repository"],
                             "ablage": {"name": f"fabrik/{spec['factory']}/{name}/{controller['namespace']}/git-token"}},
    }
    if spec.get("core") is not None:
        # Read-only kernel Git account (SPEC 4.11, Issue #13): allows nexus-kernel-node to read the private declaration
        # repository for code-kind gates without ever gaining write access; container is core/forge-token.
        konten[SCHICHT_KERN] = {"recht": "read", "scopes": ["read:repository"],
                                "ablage": {"name": f"fabrik/{spec['factory']}/{name}/core/forge-token"}}
    return {"installation": name, "factory": spec["factory"], "organisation": org, "repository": repo, "status": f"{git['statusContext']}/check",
            "webhook": WEBHOOK.format(namespace=controller["namespace"]),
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
            return r.status, (json.loads(raw) if raw else None)
        finally:
            conn.close()


class Kube:
    """Cluster and Secrets Manager access of the machine this runs on; secrets only cross stdin and return values."""

    def __init__(self, installation):
        self.installation = installation

    def kubectl(self, *args):
        r = subprocess.run(["kubectl", "--context", self.installation, *args], capture_output=True, text=True)
        if r.returncode:
            raise Fehler(f"kubectl {args[0]} failed")
        return r.stdout

    def secret(self, ns, name, key):
        out = self.kubectl("-n", ns, "get", "secret", name, "-o", "jsonpath={.data." + key.replace(".", "\\.") + "}")
        return base64.b64decode(out).decode().strip()

    def sm(self, verb, name, eingabe=None):
        """One Secrets Manager call with the caller's AWS profile; the answer is returned, never printed."""
        tail = ["--secret-string", "file:///dev/stdin"] if eingabe is not None else []
        return subprocess.run(["aws", "secretsmanager", verb, "--region", installation(self.installation)["region"], "--secret-id", name, *tail], input=eingabe, capture_output=True, text=True)

    def sm_stufen(self, name):
        """Version stages of a container from describe-secret (metadata only); None while infra/external-secrets has not made it."""
        r = self.sm("describe-secret", name)
        if r.returncode:
            if "ResourceNotFoundException" in r.stderr:
                return None
            raise Fehler("secretsmanager describe-secret failed")
        return json.loads(r.stdout or "{}").get("VersionIdsToStages") or {}

    def ablage_bereit(self, a):
        return self.sm_stufen(a["name"]) is not None

    def ablage_da(self, a):
        return any("AWSCURRENT" in s for s in (self.sm_stufen(a["name"]) or {}).values())

    def wert(self, a):
        """The current value of a container, or None; it stays in memory and is never printed."""
        r = self.sm("get-secret-value", a["name"])
        if r.returncode:
            return None
        antwort = json.loads(r.stdout)
        return (antwort["SecretString"] if "SecretString" in antwort else base64.b64decode(antwort["SecretBinary"]).decode()).strip()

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


class Bootstrap:
    def __init__(self, e, api, umgebung, dry, rotate=False):
        self.e, self.api, self.umg, self.dry, self.rotate = e, api, umgebung, dry, rotate
        self.org, self.repo = e["organisation"], e["repository"]
        self.offen, self.geloescht, self.schluessel = [], set(), None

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
        if self.umg.ablage_da(a) and not self.rotate and self.gilt(name, a):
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

    def gilt(self, name, a):
        """The stored token reads the declaration repository with the scopes it carries (Forgejo 15 refuses GET /user for
        repository-scoped tokens without read:user). It fails after an account deletion or token revocation, so a plain
        rerun recreates the account and issues a single working token."""
        wert = self.umg.wert(a)
        if not wert:
            return False
        status, repo = self.api.request("GET", f"/repos/{self.org}/{self.repo}", token=wert)
        return status == 200 and isinstance(repo, dict)

    def vorpruefung(self):
        """--rotate checks everything it needs before it deletes an account: none is an admin, owns a repository or belongs to an
        organisation (Forgejo refuses to delete it then), and the webhook's key is readable."""
        for name in self.e["konten"]:
            u = self.lies(f"/users/{name}")
            if u is None:
                continue
            self.konto_pruefen(name, u)
            self.geloescht.add(name)
        if not self.dry:
            self.schluessel = self.lies_schluessel()

    def schicht(self):
        """The declaration repository of the workspace layer (docs/SPEC.md 4.8). A second run changes nothing."""
        e, repo = self.e, f"{self.org}/{self.repo}"
        self.organisation()
        r = self.lies(f"/repos/{repo}")
        if r is None:
            self.schreibe("POST", f"/orgs/{self.org}/repos", {"name": self.repo, "private": True, "default_branch": BRANCH,
                                                              "description": "Declarations of the installation"})
        elif not r.get("private"):
            self.schreibe("PATCH", f"/repos/{repo}", {"private": True})
        # Seed, then lock: the first commit is the layer's empty tombstones.yaml, written while main has no rule yet.
        if self.lies(f"/repos/{repo}/branches/{BRANCH}") is None:
            self.schreibe("POST", f"/repos/{repo}/contents/tombstones.yaml", {
                "message": f"chore: first state of {repo}\n\nTask: {e['factory']}/{TASK}\nAgent: {AGENT}\n",
                "content": base64.b64encode(TOMBSTONES).decode()})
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
        for name, k in e["konten"].items():
            if not self.dry and not self.umg.ablage_bereit(k["ablage"]):
                raise Fehler(f"{k['ablage']['name']}: no container in Secrets Manager for the token of {name}; apply infra/external-secrets first")
        if self.rotate:
            # Forgejo deletes a token only with basic auth, which is off (routers/api/v1/api.go, /users/{username}/tokens/{id});
            # deleting the account takes all of its tokens, and konten() makes it again with one new token.
            self.vorpruefung()
            for name in sorted(self.geloescht):
                self.schreibe("DELETE", f"/admin/users/{name}")
        self.konten()
        self.schicht_hook(repo)

    def schicht_team(self, repo):
        """The team the Forgejo login maps the Keycloak group /forgejo to (templates/forgejo.yaml of infra/zentrale): write on
        code and pull requests of the declaration repository and nothing else. Other teams of the organisation are left alone."""
        name = SCHICHT_TEAM
        body = {"name": name, "description": MARKE + "/forgejo", "permission": "write", "includes_all_repositories": False,
                "can_create_org_repo": False, "units_map": {"repo.code": "write", "repo.pulls": "write"}}
        cur = {x["name"]: x for x in self.liste(f"/orgs/{self.org}/teams")}.get(name)
        if cur is None:
            self.schreibe("POST", f"/orgs/{self.org}/teams", body)
            cur = None if self.dry else {x["name"]: x for x in self.liste(f"/orgs/{self.org}/teams")}.get(name)
        elif any(cur.get(k) != body[k] for k in ("permission", "includes_all_repositories", "units_map")):
            self.schreibe("PATCH", f"/teams/{cur['id']}", body)
        self.team_repository(name, cur, repo)
        self.probe_benutzer(cur)

    def schicht_hook(self, repo):
        e, path = self.e, f"/repos/{repo}/hooks"
        want = {"type": "forgejo", "active": True, "branch_filter": "*"}
        # The events of the layer's own harness; Forgejo answers pull_request as the family pull_request_* on a read.
        events = ["pull_request", "pull_request_review", "push"]
        cur = next((h for h in self.liste(path) if (h.get("config") or {}).get("url") == e["webhook"]), None)
        if cur is not None and all(cur.get(k) == v for k, v in want.items()) and (cur.get("config") or {}).get("content_type") == "json" \
                and all(any(x == ev or x.startswith(f"{ev}_") for x in cur.get("events") or []) for ev in events) and not self.rotate:
            return
        methode, ziel = ("POST", path) if cur is None else ("PATCH", f"{path}/{cur['id']}")
        if self.dry:
            self.schreibe(methode, ziel)
            return
        geheim = self.schluessel or self.lies_schluessel()
        self.schreibe(methode, ziel, dict(want, events=events, config={"url": e["webhook"], "content_type": "json", "secret": geheim}))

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
    starte = subprocess.Popen  # a process, no file: the token never touches a file (Invariant 3)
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
