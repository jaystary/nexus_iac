#!/usr/bin/env python3
"""Idempotent bootstrap of the Forgejo of a Cell's Zentrale (Spec 48 section 2, task E7.3).

    bootstrap.py [--eingabe FILE] [--dry-run] [--rotate] [--connect 127.0.0.1:PORT] [INSTALLATION]

Without --eingabe the input is the Cell's file by the rule of infra/installationen/check.py (spec 11, "Eingabe je Cell"):
eingabe/<INSTALLATION>.json; without an installation, eingabe.json.

Brings organisation, repository, protection of main (required checks from pflicht-checks.json), teams, technical accounts, the Saat
post-receive hook, the pre-receive hook that refuses every push of bau-status and one ci-bridge webhook per repository of ci_bridge.repositories to the state of the input file
through the Forgejo REST API; a second run changes nothing. In the repositories of weitere_repositories, which another seeder
makes, it writes only the accounts that name them and, where the entry declares them, the required status contexts of their main rule (Spec 51 E13.26);
an entry with anlegen is a private, empty repository this bootstrap makes itself (Spec 12, E19.65), in an organisation of another seeder
or one of organisationen, which it makes when missing (Spec 29, E23.321); one with anlegen, lead_teams and ungeschuetzte_dateien is
the context repository of the Factory (Spec 29): main, ** pushed only by its accounts with zweige "**", and one tag rule for the lead_teams; one with anlegen and lead_teams is the
repository of a Stream: made with a first commit on main, with all its rules written here (Spec 48 section 2, E23.22), given the
files of its startdateien in one more commit while main holds only that first one (E23.173), the labels task/start and
task/angelegt where they are missing (E23.206), and given to
the teams of another seeder its fremde_teams name, each holding exactly the declared units (E23.141). lead_teams on a
repository of another seeder writes only the two team lists of its main rule (Spec 29). The accounts of entfernt it deletes
(never with purge; one that owns a repository or belongs to an organisation fails the run), other technical accounts the input does not name it reports open. --dry-run reads, then prints only the writes it would make
(method and path, never a body). With a INSTALLATION it reaches that Cell's Forgejo through its own
`kubectl --context INSTALLATION -n zentrale port-forward service/forgejo :8444` on a free local port, closed at the end; without a INSTALLATION
(the Cell of eingabe.json) through 127.0.0.1:8444; --connect names another loopback forward.
For an installation whose manifest has spec.git (the workspace layer, docs/SPEC.md 4.8) and without --eingabe it writes only
the layer's part: the organisation and the private repository of spec.git.declarationRepo with the first commit tombstones.yaml,
then the protection of main (no push; the status <spec.git.statusContext>/check once main holds installation.yaml), the team
the Keycloak group /forgejo maps to, Argo CD's read-only account with its token in Secrets Manager, and the webhook for push,
pull request and review to the layer's controller Service (WEBHOOK), signed with the key infra/external-secrets generated in
Secrets Manager. A missing container or an unreadable value there fails the run. --rotate (docs/SPEC.md 6.8) deletes each of
these technical accounts with all its tokens, makes it again with one new token in Secrets Manager, and writes the webhook's
key again from Secrets Manager.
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
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.parse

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
# The layer's part (schicht): the first commit of the declaration repository is the layer's empty tombstones.yaml (its
# docs/guide/examples/first-stream/tombstones.yaml); the team the login maps /forgejo to; Argo CD's reading account, whose
# name is also its container's in infra/external-secrets and the key the release zentrale reads.
TOMBSTONES = b"schema: workspaces/v1\ntombstones: []\n"
SCHICHT_TEAM = "deklaration"
SCHICHT_LESER = "argocd-deklaration"
NAME = re.compile(r"^[a-z][a-z0-9-]{1,38}$")
# A key chain entry forgejo-<praefix>-<konto>: 8 + 16 + 1 + 39 characters (Spec 11, Geteilt mit Absicht).
DIENST = re.compile(r"^[a-z][a-z0-9-]{1,63}$")
# shortcut: allowlist of what the three accounts need, widen it only with a new account that needs more.
SCOPES = {"read:issue", "write:issue", "read:repository", "write:repository"}
# shortcut: unit names of Forgejo 15 unverified, check on the first run; external units stay out (read-only there).
UNITS = ("repo.code", "repo.issues", "repo.pulls", "repo.releases", "repo.wiki", "repo.projects", "repo.packages", "repo.actions")
# Beside fabrik.example.org/factory, which is spec.factory of the input's Cell (spec 11 "Keine gebundenen Namen").
LABELS = {"fabrik.example.org/stream": "plattform", "fabrik.example.org/task": "t-1107-forgejo-bau", "fabrik.example.org/agent": "forgejo-bau"}
TOKEN = re.compile(r"^[0-9a-f]{40}$")
HOOK_FILE = re.compile(r"^[a-z0-9-]+\.sh$")
# The labels the Task Bridge reads (task/start) and sets (task/angelegt), with the colour of infra/zentrale/bootstrap/forgejo_referenz.go.
# graph/ziel marks the root the Forge Bridge opens for the Stream's work graph (E23.320).
STREAM_LABELS, LABEL_FARBE = ("task/start", "task/angelegt", "graph/ziel"), "546E7A"
PRE_RECEIVE = "bau-status-pre-receive.sh"  # refuses every push of the ci-bridge account (Spec 48 section 2, E14.99)
PFLICHT = HERE / "pflicht-checks.json"
HOOK_URL = re.compile(r"^https?://[a-z0-9.-]+(:[0-9]+)?/[a-z0-9/-]*$")
REPO = re.compile(r"^[a-z][a-z0-9-]{1,38}/[a-z][a-z0-9-]{1,38}$")
KONTEXT = re.compile(r"^[a-z][a-z0-9-]*/[a-z][a-z0-9-]*$")  # a status context such as stellwerk/gate
DATEI = re.compile(r"[^;\s]+")  # one protected file pattern; they reach Forgejo joined with ";"
# The one unprotected file pattern a rule of another repository may carry: shared items of the context repository (E-236 point 5).
GETEILT = "streams/*/shared/**"
GRUPPE = re.compile(r"(/[a-z][a-z0-9-]*)+")  # a Keycloak group by its full path, as the claim group_paths names it
# Every pattern above is used with fullmatch: "$" alone also matches before a final newline.
OWNERS = "Owners"  # built-in team of every organisation, not ours
ZWEIGE = re.compile(r"[a-z0-9/._-]*\*[a-z0-9/*._-]*")  # a branch pattern with at least one *, the only kind zweige takes
GLOB = "*?[{"  # a rule name with one of these is a pattern; Forgejo matches a plain name before every pattern
# Forgejo orders pattern rules by the second they were created in (created_unix), so two rules need more than a second between them.
REGEL_ABSTAND = 1.1
PIN = "task/*-pin-*"  # branches of a pin PR (Spec 56 section 13.2): a zweige pattern a Stream repository of this bootstrap takes
TASK = "task/*"  # task branches (Spec 48 section 2, E23.149): the other one, for the account that writes them and approves nothing
STARTDATEIEN = re.compile(r"startdateien/[a-z][a-z0-9-]{1,38}")  # a folder next to bootstrap.py: the first state of a Stream repository's main
SPACE_ORG = re.compile(r"^sp-[a-z0-9](?:[a-z0-9-]{0,35}[a-z0-9])?$")  # ProjectSpace organisation: sp-<slug>, 4..40 lowercase chars, no trailing hyphen
SPACE_NAME = re.compile(r"^[a-z][a-z0-9-]{0,38}[a-z0-9]$")  # Space repository name
SPACE_MEMBER = re.compile(r"^[a-z0-9][a-z0-9-]{0,38}[a-z0-9]$")  # Space member login (including digit-leading Keycloak UUIDs)
SPACE_ROLES = frozenset({"technisches-eigentum", "space-lead", "space-dev", "space-reader"})
SPACE_RESERVED_ORGS = frozenset({"sp-cell-rds", "fabrik"})


def pause():
    time.sleep(REGEL_ABSTAND)


class Fehler(Exception):
    pass


class Eingabefehler(Fehler):
    pass


def installation(name):
    """The spec of a permanent Cell of infra/installationen, or None: only such a Cell runs a Zentrale with this Forgejo."""
    pfad = HERE.parent / "installationen" / f"{name}.yaml"
    if not isinstance(name, str) or not NAME.fullmatch(name) or not pfad.is_file():
        return None
    spec = installationen.parse_yaml(pfad.read_text(encoding="utf-8"))["spec"]
    return None if "wiederaufbauVon" in spec else spec


def factory_von(name):
    """spec.factory of a permanent Cell (E23.342); an unknown Cell or one without a Factory is refused by name."""
    spec = installation(name) or {}
    if not isinstance(spec.get("factory"), str) or not NAME.fullmatch(spec["factory"]):
        raise Eingabefehler(f"{name} is no permanent Cell of infra/installationen with a Factory")
    return spec["factory"]


def schicht_eingabe(name, spec):
    """The layer's declaration repository from the manifest (docs/SPEC.md 4.8); its fields are linted by installation.schema.json."""
    git, controller = spec["git"], spec["workspaces"]["controller"]
    org, _, repo = git["declarationRepo"].partition("/")
    return {"installation": name, "organisation": org, "repository": repo, "status": f"{git['statusContext']}/check",
            "webhook": WEBHOOK.format(namespace=controller["namespace"]),
            "hmac": f"fabrik/{spec['factory']}/{name}/{controller['namespace']}/{controller['webhookSecretName']}",
            # Read-only, this repository only; the container is argocd/<SCHICHT_LESER> of infra/external-secrets.
            "konten": {SCHICHT_LESER: {"recht": "read", "scopes": ["read:repository"],
                                       "ablage": {"art": "secretsmanager", "name": f"fabrik/{spec['factory']}/{name}/argocd/{SCHICHT_LESER}"}}}}


def andere_eingaben():
    """Every input file of this root, of each Cell (Spec 11, Eingabe je Cell)."""
    # eingabe.json is the input of Cell 01 in the Cell model and absent here; only files that exist are read.
    return [p for p in [HERE / "eingabe.json", *sorted((HERE / "eingabe").glob("*.json"))] if p.is_file()]


def pruefe(e, cell=None):
    """Validate the input contract (the trust boundary of this script)."""
    def name(wert, was):
        if not isinstance(wert, str) or not NAME.fullmatch(wert):
            raise Eingabefehler(f"{was} is not a plain lowercase name")
    if not isinstance(e, dict) or installation(e.get("installation")) is None or cell not in (None, e["installation"]):
        raise Eingabefehler("installation is not a permanent Cell of infra/installationen" + (f" or not {cell}, the Cell of the run" if cell else ""))
    name(e.get("organisation"), "organisation")
    name(e.get("repository"), "repository")
    teams = e.get("teams")
    if not isinstance(teams, dict) or not teams:
        raise Eingabefehler("teams missing")
    eigenes, weitere = f"{e['organisation']}/{e['repository']}", e.get("weitere_repositories", {})
    for t, v in teams.items():
        name(t, "team")
        if not isinstance(v, dict) or not GRUPPE.fullmatch(str(v.get("gruppe"))) or v.get("recht") not in ("read", "write", "admin") \
                or not set(v) <= {"gruppe", "recht", "repository", "einheiten"}:
            raise Eingabefehler(f"team {t}: gruppe (a full path) or recht invalid")
        # A team of another repository holds exactly the units it names there and never admin (Spec 12, E19.94).
        if ("repository" in v) != ("einheiten" in v) or "repository" in v and not (
                isinstance(weitere, dict) and v["repository"] in list(weitere) and v["recht"] != "admin" and isinstance(v["einheiten"], list)
                and v["einheiten"] and len(set(map(str, v["einheiten"]))) == len(v["einheiten"]) and set(map(str, v["einheiten"])) <= set(UNITS)):
            raise Eingabefehler(f"team {t}: repository (one of weitere_repositories) and einheiten (units of {', '.join(UNITS)}) go together, never with admin")
    eigene = {t for t, v in teams.items() if "repository" not in v}
    if e.get("eigentuemer_gruppe") not in {teams[t]["gruppe"] for t in eigene}:
        raise Eingabefehler("eigentuemer_gruppe is not the gruppe of one of the teams of the organisation")
    schutz = e.get("schutz") or {}
    for key in ("review_team", "merge_team"):
        if schutz.get(key) not in eigene:
            raise Eingabefehler(f"schutz.{key} is not one of the teams of the organisation")
    if not all(isinstance(p, str) and DATEI.fullmatch(p) for p in schutz.get("geschuetzte_dateien", [])):
        raise Eingabefehler("schutz.geschuetzte_dateien invalid")
    def weiteres(r, v):
        if not (REPO.fullmatch(r) and isinstance(v, dict)):
            return False
        k, kontexte, lead, fremd = set(v), v.get("pflicht_kontexte", []), v.get("lead_teams", []), v.get("fremde_teams", {})
        return ((k <= {"pflicht_kontexte", "ungeschuetzte_dateien", "lead_teams"} or k == {"anlegen"}
                 or {"anlegen", "lead_teams"} <= k <= {"anlegen", "lead_teams", "pflicht_kontexte", "fremde_teams", "startdateien"}
                 # The context repository: Forgejo refuses a tag rule that allows nobody, so it has a lead team.
                 or {"anlegen", "lead_teams", "ungeschuetzte_dateien"} <= k <= {"anlegen", "lead_teams", "ungeschuetzte_dateien", "pflicht_kontexte"} and bool(lead))
                and v.get("anlegen", True) is True and v.get("ungeschuetzte_dateien", []) in ([], [GETEILT])
                and isinstance(kontexte, list) and all(isinstance(c, str) and KONTEXT.fullmatch(c) for c in kontexte) and len(set(kontexte)) == len(kontexte)
                # Forgejo runs a merge as a push of the one who merges, so a team on the lists needs write on the code of this repository.
                and isinstance(lead, list) and len(set(map(str, lead))) == len(lead)
                and all(isinstance(t, str) and t in teams and teams[t].get("repository") == r and teams[t]["recht"] == "write"
                        and "repo.code" in teams[t]["einheiten"] for t in lead)
                # A team of another seeder names the units it must hold, so the repository never gives more than declared (E23.141).
                and isinstance(fremd, dict) and all(isinstance(t, str) and NAME.fullmatch(t) and t not in teams and isinstance(u, dict) and u
                                                    and all(x in UNITS and m in ("read", "write") for x, m in u.items()) for t, u in fremd.items()))
    if not isinstance(weitere, dict) or eigenes in weitere or not all(weiteres(r, v) for r, v in weitere.items()):
        raise Eingabefehler("weitere_repositories is {<org>/<repo>: {pflicht_kontexte: [<a>/<b>, ...], ungeschuetzte_dateien: [" + GETEILT + "], "
                            "lead_teams: [<team with write on repo.code of this repository>, ...]}} "
                            "([] for none, no field: rule untouched), each context and team once, "
                            "or {anlegen: true} alone for a repository this bootstrap makes, or {anlegen: true, lead_teams, pflicht_kontexte, "
                            "fremde_teams: {<team of another seeder, not of teams>: {<unit>: read|write}}, startdateien: startdateien/<name>} "
                            "for the repository of a Stream, or {anlegen: true, lead_teams: [<at least one>], ungeschuetzte_dateien, pflicht_kontexte} "
                            "for the context repository, never the own repository")
    orgs = e.get("organisationen", [])
    if not (isinstance(orgs, list) and len(set(map(str, orgs))) == len(orgs) and all(
            isinstance(o, str) and o != e["organisation"] and any(r.split("/")[0] == o and v.get("anlegen") for r, v in weitere.items()) for o in orgs)):
        raise Eingabefehler("organisationen names organisations of repositories with anlegen, each once, never the own organisation")
    for v in weitere.values():
        if "startdateien" in v:
            startdateien(v["startdateien"])
    for konto, k in (e.get("konten") or {}).items():
        name(konto, "konto")
        if k.get("repository", eigenes) not in [eigenes, *weitere]:  # a list: an unhashable value is refused, not a crash
            raise Eingabefehler(f"konto {konto}: repository is neither the own one nor one of weitere_repositories")
        scopes = k.get("scopes")
        if k.get("recht") not in ("read", "write") or not scopes or not set(scopes) <= SCOPES:
            raise Eingabefehler(f"konto {konto}: recht or scopes invalid")
        if k["recht"] == "read" and any(s.startswith("write:") for s in scopes):
            raise Eingabefehler(f"konto {konto}: a read-only account gets no write scope")
        if "zweige" in k and not (isinstance(k["zweige"], str) and ZWEIGE.fullmatch(k["zweige"]) and k["recht"] == "write" and k.get("repository") in weitere):
            raise Eingabefehler(f"konto {konto}: zweige is a branch pattern with *, for a write account of one of weitere_repositories")
        # Any other pattern would need a rule of its own in the order of stream_regeln, which only deleting rules could make.
        if "zweige" in k and eigener_stream(weitere[k["repository"]]) and k["zweige"] not in (("**",) if kontext_repo(weitere[k["repository"]]) else (PIN, TASK)):
            raise Eingabefehler(f"konto {konto}: zweige in the repository of a Stream this bootstrap makes is {PIN}, {TASK} or absent, in the context repository ** or absent")
        lesen = k.get("lesen", [])
        if not (isinstance(lesen, list) and all(isinstance(r, str) and r in weitere and r != k.get("repository", eigenes) for r in lesen) and len(set(lesen)) == len(lesen)):
            raise Eingabefehler(f"konto {konto}: lesen names repositories of weitere_repositories other than its own, each once")
        a = k.get("ablage") or {}
        secret = a.get("art") == "secret" and NAME.fullmatch(a.get("namespace", "")) and NAME.fullmatch(a.get("name", ""))
        kette = a.get("art") == "schluesselbund" and DIENST.fullmatch(a.get("dienst", ""))
        # fabrik/<factory>/<installation>/<namespace>/<name>: a container of infra/external-secrets for this cell (Spec 51, E14.14m)
        sm = a.get("art") == "secretsmanager" and re.fullmatch(rf"fabrik/[a-z0-9-]+/{re.escape(e['installation'])}/[a-z0-9-]+/[a-z0-9-]+", str(a.get("name", "")))
        if not (secret or kette or sm):
            raise Eingabefehler(f"konto {konto}: ablage invalid")
        fmt = a.get("format", "token")
        if fmt not in ("token", "argocd-repository") or (fmt != "token" and not (secret and k["recht"] == "read" and a["namespace"] == "argocd")):
            raise Eingabefehler(f"konto {konto}: ablage format invalid (argocd-repository needs a secret in namespace argocd and recht read)")
    # The laptop key chain is one for every Cell (Spec 11, Geteilt mit Absicht): a further Cell names its entries
    # forgejo-<praefix>-<konto>, and no entry may stand in another Cell's input, or the bootstrap finds it and issues no token, or -U overwrites it.
    dienste = {k["ablage"]["dienst"] for k in (e.get("konten") or {}).values() if k["ablage"]["art"] == "schluesselbund"}
    namen = installation(e["installation"]).get("namen") or {}
    for d in sorted(d for d in dienste if not d.startswith(f"forgejo-{namen.get('praefix')}-")):
        raise Eingabefehler(f"ablage dienst {d}: the key chain entry of a further Cell is forgejo-{namen.get('praefix')}-<konto>")
    for pfad in andere_eingaben():
        andere = json.loads(pfad.read_text(encoding="utf-8"))
        geteilt = sorted(dienste & {k.get("ablage", {}).get("dienst") for k in (andere.get("konten") or {}).values()})
        if andere.get("installation") != e["installation"] and geteilt:
            raise Eingabefehler(f"ablage dienst {', '.join(geteilt)}: the key chain entry of {andere.get('installation')} ({pfad.name})")
    w = e.get("ci_bridge")
    if not isinstance(w, dict) or set(w) != {"url", "namespace", "konto", "repositories"} or not HOOK_URL.fullmatch(str(w.get("url"))) \
            or not NAME.fullmatch(str(w.get("namespace"))):
        raise Eingabefehler("ci_bridge is {url, namespace, konto, repositories}")
    # The account gets write on every repository of the bridge; one the input declares read-only must not.
    if not NAME.fullmatch(str(w["konto"])) or (e.get("konten") or {}).get(w["konto"], {}).get("recht", "write") != "write":
        raise Eingabefehler("ci_bridge.konto is no account name or a read-only account of konten")
    repos = w["repositories"]
    if not isinstance(repos, dict) or f"{e['organisation']}/{e['repository']}" not in repos or len(set(repos.values())) != len(repos) \
            or not all(REPO.fullmatch(r) and isinstance(n, str) and NAME.fullmatch(n) for r, n in repos.items()):
        raise Eingabefehler("ci_bridge.repositories is {<org>/<repo>: secret}, each secret once, the repository of the input among them")
    entfernt = e.get("entfernt", [])
    if not isinstance(entfernt, list) or not all(isinstance(n, str) and NAME.fullmatch(n) for n in entfernt) or len(set(entfernt)) != len(entfernt):
        raise Eingabefehler("entfernt is a list of account names, each once")
    # The same name as an account to keep would be made and deleted in one run.
    if set(entfernt) & {*(e.get("konten") or {}), w["konto"]}:
        raise Eingabefehler("entfernt names an account of konten or the ci_bridge account")
    hook = e.get("post_receive")
    if not isinstance(hook, str) or not HOOK_FILE.fullmatch(hook) or not (HERE / hook).is_file():
        raise Eingabefehler("post_receive is not a hook file next to bootstrap.py")
    raeume = e.get("projektraeume")
    if raeume is not None:
        if not isinstance(raeume, dict):
            raise Eingabefehler("projektraeume must be an object mapping <sp-org> -> Space spec")
        gesperrte_orgs = SPACE_RESERVED_ORGS | {e["organisation"], *orgs, *(r.split("/")[0] for r in weitere)}
        gesehene_gruppen = {e["eigentuemer_gruppe"], *(v["gruppe"] for v in teams.values())}
        for org, sp in raeume.items():
            if not isinstance(org, str) or not SPACE_ORG.fullmatch(org) or org in gesperrte_orgs:
                raise Eingabefehler(f"projektraeume: organisation {org!r} is malformed or reserved")
            if not isinstance(sp, dict) or not {"repositories", "teams"} <= set(sp) <= {"repositories", "teams", "mitglieder"}:
                raise Eingabefehler(f"projektraeume.{org}: requires repositories and teams (optional mitglieder)")
            sp_repos = sp["repositories"]
            if (not isinstance(sp_repos, list) or not sp_repos
                    or not all(isinstance(r, str) and SPACE_NAME.fullmatch(r) for r in sp_repos)
                    or len(set(sp_repos)) != len(sp_repos)):
                raise Eingabefehler(f"projektraeume.{org}.repositories must be a non-empty list of unique repository names")
            sp_teams = sp["teams"]
            if not isinstance(sp_teams, dict) or not sp_teams:
                raise Eingabefehler(f"projektraeume.{org}.teams must be a non-empty object")
            for tname, tv in sp_teams.items():
                if not isinstance(tname, str) or tname.lower() == OWNERS.lower() or tname not in SPACE_ROLES:
                    raise Eingabefehler(f"projektraeume.{org}.teams.{tname!r}: only declared Space roles allowed, never {OWNERS}")
                if not isinstance(tv, dict) or set(tv) != {"gruppe", "recht"}:
                    raise Eingabefehler(f"projektraeume.{org}.teams.{tname}: must declare gruppe and recht")
                if not isinstance(tv.get("gruppe"), str) or not GRUPPE.fullmatch(tv["gruppe"]):
                    raise Eingabefehler(f"projektraeume.{org}.teams.{tname}: gruppe must be a full Keycloak group path")
                if tv["gruppe"] in gesehene_gruppen:
                    raise Eingabefehler(f"projektraeume.{org}.teams.{tname}: gruppe {tv['gruppe']} duplicates another Space, Stream or owner group")
                gesehene_gruppen.add(tv["gruppe"])
                if tv.get("recht") not in ("read", "write"):
                    raise Eingabefehler(f"projektraeume.{org}.teams.{tname}: recht must be read or write, never admin")
                if tname == "space-reader" and tv["recht"] != "read":
                    raise Eingabefehler(f"projektraeume.{org}.teams.space-reader: recht must be read")
            sp_mitglieder = sp.get("mitglieder", {})
            if not isinstance(sp_mitglieder, dict):
                raise Eingabefehler(f"projektraeume.{org}.mitglieder must be an object")
            for tname, mitglieder in sp_mitglieder.items():
                if not isinstance(tname, str) or tname.lower() == OWNERS.lower() or tname not in sp_teams:
                    raise Eingabefehler(f"projektraeume.{org}.mitglieder.{tname!r}: team is undeclared or forbidden")
                if (not isinstance(mitglieder, list)
                        or not all(isinstance(u, str) and SPACE_MEMBER.fullmatch(u) for u in mitglieder)
                        or len(set(mitglieder)) != len(mitglieder)):
                    raise Eingabefehler(f"projektraeume.{org}.mitglieder.{tname}: members must be unique lowercase logins or UUIDs")
    return e


def startdateien(ordner):
    """The files of a startdateien folder by their path in the repository; an empty folder, a link or another place is refused."""
    wurzel = HERE / str(ordner)
    alle = sorted(wurzel.rglob("*")) if STARTDATEIEN.fullmatch(str(ordner)) and wurzel.is_dir() and not wurzel.is_symlink() else []
    dateien = {p.relative_to(wurzel).as_posix(): p for p in alle if p.is_file() and "__pycache__" not in p.parts}
    if not dateien or any(p.is_symlink() for p in alle):
        raise Eingabefehler(f"startdateien {ordner} is no folder of plain files next to bootstrap.py")
    return {pfad: p.read_bytes() for pfad, p in dateien.items()}


def team_org(e, t):
    """A team lives in the organisation of its repository, or in the own one."""
    return t["repository"].split("/")[0] if "repository" in t else e["organisation"]


def gruppen_team_abbildung(e):
    """The --group-team-map of the OIDC source (infra/zentrale/templates/forgejo.yaml) derived from the input."""
    out = {}
    for team, t in e["teams"].items():
        out.setdefault(t["gruppe"], {}).setdefault(team_org(e, t), []).append(team)
    # Owners is built in; the mapping only adds members at login, so the org never depends on a local admin account.
    out[e["eigentuemer_gruppe"]][e["organisation"]].append(OWNERS)
    # Space roles map strictly to their dedicated Space org teams, never to Owners (Spec 64, AK-64-12).
    for org, sp in sorted((e.get("projektraeume") or {}).items()):
        for team, t in sorted(sp["teams"].items()):
            out.setdefault(t["gruppe"], {}).setdefault(org, []).append(team)
    return out


def pflicht_checks():
    """Required checks of main (AK-48-12): exactly the file's contexts once it is switched on, none before."""
    p = json.loads(PFLICHT.read_text())
    if not isinstance(p.get("aktiv"), bool) or not p.get("kontexte") or not all(isinstance(k, str) and k.startswith("bau/") for k in p["kontexte"]):
        raise Eingabefehler("pflicht-checks.json is {aktiv: bool, kontexte: [bau/...]}")
    return p["kontexte"] if p["aktiv"] else []


def schutzregel(e):
    s, checks = e["schutz"], pflicht_checks()
    return {
        "rule_name": BRANCH,
        "enable_push": False, "enable_push_whitelist": False, "push_whitelist_usernames": [], "push_whitelist_teams": [],
        # Forgejo 15 (gitea 1.22 base) has no enable_force_push: its pre-receive hook refuses every force push to a protected branch.
        "apply_to_admins": True,
        "enable_merge_whitelist": True, "merge_whitelist_usernames": [], "merge_whitelist_teams": [s["merge_team"]],
        "required_approvals": 1, "enable_approvals_whitelist": True, "approvals_whitelist_username": [],
        "approvals_whitelist_teams": [s["review_team"]], "block_on_rejected_reviews": True, "dismiss_stale_approvals": True,
        "enable_status_check": bool(checks), "status_check_contexts": checks,
        "protected_file_patterns": ";".join(s.get("geschuetzte_dateien", [])),
    }


def eigener_stream(r):
    """An entry of weitere_repositories that is the repository of a Stream: this bootstrap makes it and writes all its rules."""
    return bool(r.get("anlegen")) and "lead_teams" in r


def kontext_repo(r):
    """The context repository of the Factory made here (Spec 29): rules of its own, no labels of the Task Bridge."""
    return eigener_stream(r) and "ungeschuetzte_dateien" in r


def stream_regeln(e, repo):
    """The rules of a Stream repository this bootstrap makes, the patterns in the order Forgejo must apply them (Spec 48
    section 2, E23.22). The rule of the pin branches is always there and names the account that declares zweige on the
    repository, so an account that comes later changes a list and no order."""
    r = e["weitere_repositories"][repo]
    lead, checks = sorted(r["lead_teams"]), r.get("pflicht_kontexte", [])
    pin, task = (sorted(n for n, k in e["konten"].items() if k.get("repository") == repo and k.get("zweige") == m) for m in (PIN, TASK))
    zu = {"enable_push": False, "enable_push_whitelist": False, "push_whitelist_usernames": [], "push_whitelist_teams": []}
    niemand = {"enable_merge_whitelist": True, "merge_whitelist_usernames": [], "merge_whitelist_teams": []}
    main = {"rule_name": BRANCH, **zu, "apply_to_admins": True, "enable_merge_whitelist": True, "merge_whitelist_usernames": [], "merge_whitelist_teams": lead,
            "required_approvals": 1, "enable_approvals_whitelist": True, "approvals_whitelist_username": [], "approvals_whitelist_teams": lead,
            "block_on_rejected_reviews": True, "dismiss_stale_approvals": True, "enable_status_check": bool(checks), "status_check_contexts": checks}
    if kontext_repo(r):  # Spec 29: shared items on main without a PR, every other branch only the Hold Queue's writer
        schreiber = sorted(n for n, k in e["konten"].items() if k.get("repository") == repo and k.get("zweige") == "**")
        return [{**main, "unprotected_file_patterns": ";".join(r["ungeschuetzte_dateien"])},
                {"rule_name": "**", "enable_push": True, "enable_push_whitelist": True, "push_whitelist_usernames": schreiber, "push_whitelist_teams": [], **niemand}]
    return [
        main,
        {"rule_name": PIN, "enable_push": True, "enable_push_whitelist": True, "push_whitelist_usernames": pin, "push_whitelist_teams": [], **niemand},
        # The author of a pull request is never the lead who approves it: task branches are this account's alone (E23.149).
        {"rule_name": TASK, **({"enable_push": True, "enable_push_whitelist": True, "push_whitelist_usernames": task, "push_whitelist_teams": []} if task else zu), **niemand},
        {"rule_name": "**", "enable_push": True, "enable_push_whitelist": True, "push_whitelist_usernames": [], "push_whitelist_teams": lead, **niemand},
    ]


def gleich(cur, want):
    """The rule holds every declared field; a list counts as a set of names and null as empty."""
    return all(sorted(cur.get(k) or []) == sorted(v) if isinstance(v, list) else cur.get(k) == v for k, v in want.items())


MARKE = "Keycloak group "  # the description of every team this bootstrap makes; other seeders' teams in an organisation lack it


def team_koerper(name, t):
    units = {} if t["recht"] == "admin" else {u: t["recht"] for u in t.get("einheiten", UNITS)}
    return {"name": name, "description": MARKE + t["gruppe"], "permission": t["recht"],
            "includes_all_repositories": "repository" not in t, "can_create_org_repo": False, "units_map": units}


class Forgejo:
    """REST client; the TLS name is checked against the cluster name while the socket goes to the port-forward."""

    def __init__(self, token, ca_pem, connect):
        self.token, self.connect = token, connect
        self.ctx = ssl.create_default_context(cadata=ca_pem)

    def request(self, method, path, body=None):
        outer = self

        class Verbindung(http.client.HTTPSConnection):
            def connect(self):
                sock = socket.create_connection(outer.connect, 30)
                self.sock = outer.ctx.wrap_socket(sock, server_hostname=HOST)

        conn = Verbindung(HOST, PORT, timeout=30)
        try:
            conn.request(method, "/api/v1" + path, json.dumps(body) if body is not None else None,
                         {"Authorization": "token " + self.token, "Accept": "application/json", "Content-Type": "application/json"})
            r = conn.getresponse()
            raw = r.read()
            return r.status, (json.loads(raw) if raw else None)
        finally:
            conn.close()


class Kube:
    """Cluster and key chain access of the machine Root runs this on; secrets only cross stdin and return values."""

    def __init__(self, installation, repo_url, factory):
        self.installation, self.repo_url = installation, repo_url
        self.labels = {"fabrik.example.org/factory": factory, **LABELS}

    def kubectl(self, *args, eingabe=None):
        r = subprocess.run(["kubectl", "--context", self.installation, *args], input=eingabe, capture_output=True, text=True)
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
        if a["art"] == "secretsmanager":
            return self.sm_stufen(a["name"]) is not None
        if a["art"] == "secret":
            return bool(self.kubectl("get", "namespace", a["namespace"], "--ignore-not-found", "-o", "name").strip())
        return shutil.which("security") is not None

    def ablage_da(self, a):
        if a["art"] == "secretsmanager":
            return any("AWSCURRENT" in s for s in (self.sm_stufen(a["name"]) or {}).values())
        if not self.ablage_bereit(a):
            return False
        if a["art"] == "secret":
            return bool(self.kubectl("-n", a["namespace"], "get", "secret", a["name"], "--ignore-not-found", "-o", "name").strip())
        return subprocess.run(["security", "find-generic-password", "-s", a["dienst"]], capture_output=True).returncode == 0

    def ablegen(self, a, konto, wert, repo=None):
        if a["art"] == "secret":
            argo = a.get("format") == "argocd-repository"  # the shape Argo CD reads a repository from (Spec 48, AK-48-43)
            # Argo CD finds the Secret by the exact URL: that of the account's repository, the input's own without one (E21.167).
            url = self.repo_url if repo is None else f"https://{HOST}:{PORT}/{repo}.git"
            daten = {"type": "git", "url": url, "username": konto, "password": wert} if argo else {"token": wert}
            labels = dict(self.labels, **{"argocd.argoproj.io/secret-type": "repository"}) if argo else self.labels
            secret = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": a["name"], "namespace": a["namespace"], "labels": labels},
                      "type": "Opaque", "data": {k: base64.b64encode(v.encode()).decode() for k, v in daten.items()}}
            self.kubectl("apply", "-f", "-", eingabe=json.dumps(secret))
        elif a["art"] == "secretsmanager":  # the token travels on stdin only; the container and its key belong to infra/external-secrets
            if self.sm("put-secret-value", a["name"], eingabe=wert).returncode:
                raise Fehler("secretsmanager put-secret-value failed")
        else:  # `security -i` reads the command from stdin, so the token never shows in a process list
            r = subprocess.run(["security", "-i"], input=f"add-generic-password -U -s {a['dienst']} -a {konto} -w {wert}\n", capture_output=True, text=True)
            if r.returncode:
                raise Fehler("key chain add failed")

    def token_ausstellen(self, konto, scopes):
        # Basic auth is off in the chart, so the token API is unusable; the CLI precedent is forgejoAdminCLI in infra/zentrale/bootstrap/forgejo_kontext.go.
        # A fresh name per issue: Forgejo refuses a used name, and a token whose write failed stays valid under its name.
        name = f"{konto}-{secrets.token_hex(4)}"
        print(f"issued: token {name} of {konto}")
        return self.kubectl("-n", "zentrale", "exec", "deploy/forgejo", "-c", "forgejo", "--", "/app/gitea/forgejo-cli", "--config", "/etc/forgejo/app.ini",
                            "admin", "user", "generate-access-token", "--username", konto, "--token-name", name, "--scopes", ",".join(scopes), "--raw").strip()


class Bootstrap:
    def __init__(self, e, api, umgebung, dry, rotate=False):
        self.e, self.api, self.umg, self.dry, self.rotate = e, api, umgebung, dry, rotate
        self.org, self.repo = e["organisation"], e["repository"]
        self.factory = factory_von(e["installation"])
        self.offen = []
        self.da = {}  # other repositories: there or not, read once per run

    def vorhanden(self, repo):
        """The own repository, or another one that exists. Another seeder makes those (pilot/referenz: infra/zentrale,
        forgejo-referenz) or weitere() of this run, so a missing one is open and gets nothing written."""
        if repo == f"{self.org}/{self.repo}":
            return True
        if repo not in self.da:
            self.da[repo] = self.lies(f"/repos/{repo}") is not None
            if not self.da[repo]:
                self.offen.append(repo)
                print(f"open: {repo}: repository missing, nothing written there; run again when it exists")
        return self.da[repo]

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
        """The own organisation and those of organisationen (the Factory's in a further Cell, Spec 29 E23.321), each private."""
        for org in [self.org, *self.e.get("organisationen", [])]:
            o = self.lies(f"/orgs/{org}")
            if o is None:
                self.schreibe("POST", "/orgs", {"username": org, "full_name": org, "visibility": "private"})
            elif o.get("visibility") != "private":
                self.schreibe("PATCH", f"/orgs/{org}", {"visibility": "private"})

    def repository(self):
        r = self.lies(f"/repos/{self.org}/{self.repo}")
        if r is None:
            self.schreibe("POST", f"/orgs/{self.org}/repos", {"name": self.repo, "private": True, "default_branch": BRANCH, "description": "Factory"})
        elif not r.get("private"):
            self.schreibe("PATCH", f"/repos/{self.org}/{self.repo}", {"private": True})

    def weitere(self):
        """Repositories this bootstrap makes besides its own (anlegen, Spec 12 E19.65): private and empty, in an organisation
        another seeder made or one of organisationen (organisation() made it). Forgejo refusing to make one leaves it open and does not fail the run: root_push.sh runs this
        bootstrap to restore the protection of main, and a synthetic repository must not turn that red."""
        for repo, r in self.e.get("weitere_repositories", {}).items():
            if not r.get("anlegen") or self.lies(f"/repos/{repo}") is not None:
                continue
            org, name = repo.split("/")
            body = {"name": name, "private": True}
            if eigener_stream(r):  # main must exist before its rule closes it (the call of forgejo-kontext)
                body.update(auto_init=True, default_branch=BRANCH, readme="Default")
            try:
                self.schreibe("POST", f"/orgs/{org}/repos", body)
            except Fehler:
                continue  # vorhanden reports it open
            self.da[repo] = True  # in a dry run too, so the plan shows the accounts that follow

    def schutz(self, want=None):
        want, path = want or schutzregel(self.e), f"/repos/{self.org}/{self.repo}/branch_protections"
        cur = self.lies(f"{path}/{BRANCH}")
        if cur is None:
            self.schreibe("POST", path, want)
        elif any(cur.get(k) != v for k, v in want.items()):
            self.schreibe("PATCH", f"{path}/{BRANCH}", want)
        else:
            return
        if not self.dry:  # a field Forgejo ignores must not leave main open unnoticed (AK-48-02)
            cur = self.lies(f"{path}/{BRANCH}") or {}
            bad = sorted(k for k, v in want.items() if cur.get(k) != v)
            if bad:
                raise Fehler("protection of main not as requested: " + ", ".join(bad))

    def regelfelder(self):
        """Declared fields of main in the other repositories, on a rule their seeder made: the required status contexts
        (Spec 51 E13.26), the unprotected file pattern of shared items (Spec 46 section 3.3, E-236 point 5) and the teams that
        approve and merge besides the seeder's users (Spec 29, E23.22). An empty list declares none and switches it off; a
        field not in the input stays with the seeder. A missing rule is open and never created here, or this bootstrap would
        write the whole rule; it does that only for a repository it makes (stream_regeln)."""
        felder = {"pflicht_kontexte": ("required checks", lambda v: {"enable_status_check": bool(v), "status_check_contexts": v}),
                  "ungeschuetzte_dateien": ("unprotected files", lambda v: {"unprotected_file_patterns": ";".join(v)}),
                  "lead_teams": ("lead teams", lambda v: {"merge_whitelist_teams": sorted(v), "approvals_whitelist_teams": sorted(v)})}

        def stand(rule, want):  # a missing or null value counts as empty
            s = {"enable_status_check": bool(rule.get("enable_status_check")), "status_check_contexts": rule.get("status_check_contexts") or [],
                 "unprotected_file_patterns": rule.get("unprotected_file_patterns") or "",
                 "merge_whitelist_teams": sorted(rule.get("merge_whitelist_teams") or []),
                 "approvals_whitelist_teams": sorted(rule.get("approvals_whitelist_teams") or [])}
            return {k: s[k] for k in want}
        for repo, r in self.e.get("weitere_repositories", {}).items():
            if r.get("anlegen") or not set(r) & set(felder) or not self.vorhanden(repo):  # no field: the rule belongs to its seeder alone
                continue
            path = f"/repos/{repo}/branch_protections/{BRANCH}"
            cur = self.lies(path)
            if cur is None:
                self.offen.append(f"{repo} {BRANCH}")
                print(f"open: {repo} {BRANCH}: protection rule missing, its seeder makes it; run again when it exists")
                continue
            for feld, (was, koerper) in felder.items():
                if feld not in r or stand(cur, want := koerper(r[feld])) == want:
                    continue
                self.schreibe("PATCH", path, want)
                if not self.dry and stand(self.lies(path) or {}, want) != want:
                    raise Fehler(f"{was} of {repo} {BRANCH} not as requested")

    def teams(self, eigene):
        """The own organisation (eigene) holds exactly the input's teams besides Owners. In the organisation of another
        repository (pilot: forgejo-referenz and forgejo-kontext make teams there too) only this bootstrap's own teams are touched."""
        orgs = {team_org(self.e, t) for t in self.e["teams"].values()} | {r.split("/")[0] for r in self.e.get("weitere_repositories", {})}
        for org in [self.org] if eigene else sorted(orgs - {self.org}):
            have = {t["name"]: t for t in self.liste(f"/orgs/{org}/teams")}
            want = {name: t for name, t in self.e["teams"].items() if team_org(self.e, t) == org}
            for name, t in want.items():
                if "repository" in t and not self.vorhanden(t["repository"]):
                    continue
                body, cur = team_koerper(name, t), have.get(name)
                if cur is None:
                    self.schreibe("POST", f"/orgs/{org}/teams", body)
                elif any(cur.get(k) != body[k] for k in ("permission", "includes_all_repositories")) or (t["recht"] != "admin" and cur.get("units_map") != body["units_map"]):
                    self.schreibe("PATCH", f"/teams/{cur['id']}", body)
                if "repository" in t:
                    self.team_repository(name, cur, t["repository"])
            for name, cur in have.items():  # the group left the input, so the team goes; members are never touched
                if name != OWNERS and name not in want and (org == self.org or (cur.get("description") or "").startswith(MARKE)):
                    self.schreibe("DELETE", f"/teams/{cur['id']}")

    def team_repository(self, name, cur, repo):
        """Exactly one repository at a team of another repository; by name, so the dry run shows the path the run writes."""
        have = set() if cur is None else {r["full_name"] for r in self.liste(f"/teams/{cur['id']}/repos")}
        if repo not in have:
            self.schreibe("PUT", f"/repos/{repo}/teams/{name}")
        for other in sorted(have - {repo}):
            self.schreibe("DELETE", f"/repos/{other}/teams/{name}")

    def fremde_teams(self):
        """A Stream repository of this bootstrap given to teams of another seeder (Spec 48 section 2, E23.141: task-bridge of
        forgejo-referenz, so the forge-bridge reaches it). Only the repository at the team is written, never the team: one
        that would hold more than the input declares gets nothing, a missing one is open."""
        for repo, r in self.e.get("weitere_repositories", {}).items():
            if not r.get("fremde_teams") or not self.vorhanden(repo):
                continue
            have = {t["name"]: t for t in self.liste(f"/orgs/{repo.split('/')[0]}/teams")}
            for name, einheiten in r["fremde_teams"].items():
                t = have.get(name)
                if t is None:
                    self.offen.append(f"{repo} {name}")
                    print(f"open: {repo} {name}: team of another seeder missing, the repository is not given to it; run again when it exists")
                    continue
                units = {u: m for u, m in (t.get("units_map") or {}).items() if m != "none"}
                # A team with the description of this bootstrap's teams never gets here: teams() deleted it, it is not in teams.
                if units != einheiten or t.get("includes_all_repositories") is not False or t.get("permission") not in ("read", "write"):
                    raise Fehler(f"team {name} is no team of another seeder with exactly the declared units on its own repositories, {repo} not given to it")
                repos = lambda: {x["full_name"] for x in self.liste(f"/teams/{t['id']}/repos")}  # noqa: E731
                if repo in repos():
                    continue
                self.schreibe("PUT", f"/repos/{repo}/teams/{name}")
                if not self.dry and repo not in repos():
                    raise Fehler(f"team {name} not at {repo}")

    def konten(self):
        for name, k in self.e["konten"].items():
            repo = k.get("repository", f"{self.org}/{self.repo}")
            if not self.vorhanden(repo):  # its right and its token would be for nothing
                continue
            u = self.lies(f"/users/{name}")
            if u is None:
                # The password is random, unused (local sign-in is off) and kept nowhere.
                self.schreibe("POST", "/admin/users", {"username": name, "email": f"{name}@fabrik.invalid", "password": secrets.token_urlsafe(32),
                                                       "must_change_password": False, "visibility": "private", "send_notify": False})
                u = None if self.dry else self.lies(f"/users/{name}")
            elif u.get("is_admin"):
                raise Fehler(f"technical account {name} must not be an admin")
            if u is not None:
                # What reads an account's commits binds its id (writerID of sharedForge, Spec 46 Stand E22.63); an id is no secret.
                if type(u.get("id")) is not int or u["id"] < 1:
                    raise Fehler(f"account {name} has no valid id")
                print(f"account {name} id={u['id']}")
            # lesen: read on further repositories, the source of what the account writes in its own (Spec 46 section 3.3, E22.61)
            for r, recht in [(repo, k["recht"]), *((r, "read") for r in k.get("lesen", []) if self.vorhanden(r))]:
                perm = self.lies(f"/repos/{r}/collaborators/{name}/permission")
                if (perm or {}).get("permission") != recht:
                    self.schreibe("PUT", f"/repos/{r}/collaborators/{name}", {"permission": recht})
            self.token(name, k)

    def zweigregeln(self):
        """A konto with zweige may push only to branches of that pattern (Spec 56 section 13.2, the account of the pin PR):
        one pattern rule in its repository with the account as the only pusher and nobody who merges into it. Forgejo
        applies the first pattern rule by creation second, and the rules of the repository's seeder (task/*, **) are
        older and would match first. So every older pattern rule is made again, unchanged and in its order, after this
        one. Between the two calls its branches fall to the next rule; a rule that cannot be made again stops the run
        with its content."""
        for name, k in self.e["konten"].items():
            muster, repo = k.get("zweige"), k.get("repository")
            # The rule of a Stream repository this bootstrap makes is stream_regeln's, made first there without any delete.
            if not muster or eigener_stream(self.e["weitere_repositories"][repo]) or not self.vorhanden(repo):
                continue
            path = f"/repos/{repo}/branch_protections"
            want = {"rule_name": muster, "enable_push": True, "enable_push_whitelist": True, "push_whitelist_usernames": [name],
                    "push_whitelist_teams": [], "enable_merge_whitelist": True, "merge_whitelist_usernames": [], "merge_whitelist_teams": []}

            def stand():
                globs = sorted((r for r in self.liste(path) if any(c in r["rule_name"] for c in GLOB)), key=lambda r: r["created_at"])
                cur = next((r for r in globs if r["rule_name"] == muster), None)
                first = bool(globs) and globs[0] is cur and (len(globs) == 1 or globs[1]["created_at"] != cur["created_at"])
                return globs, cur, cur is not None and all(cur.get(f) == v for f, v in want.items()) and first

            globs, cur, ok = stand()
            if ok:
                continue
            kern = lambda r: {f: v for f, v in r.items() if f not in ("created_at", "updated_at", "branch_name")}  # noqa: E731
            rule = lambda r: f"{path}/{urllib.parse.quote(r['rule_name'], safe='')}"  # noqa: E731
            if cur is not None:
                self.schreibe("DELETE", rule(cur))
            self.schreibe("POST", path, want)
            for r in globs:
                if r is cur:
                    continue
                body = kern(r)
                if not self.dry:
                    pause()
                self.schreibe("DELETE", rule(r))
                try:
                    self.schreibe("POST", path, body)
                except Fehler as err:
                    raise Fehler(f"{err}; open: rule {r['rule_name']} of {repo} is deleted and not made again, make it with this content: {json.dumps(body, sort_keys=True)}")
            if not self.dry:  # Forgejo drops a whitelist entry without the matching right silently
                again, _, ok = stand()
                kept = {r["rule_name"]: kern(r) for r in again}
                lost = [r["rule_name"] for r in globs if r is not cur and kept.get(r["rule_name"]) != kern(r)]
                if not ok or lost:
                    raise Fehler(f"branch rule {muster} of {repo} not as requested, or not before the older rules" + (f"; changed: {', '.join(lost)}" if lost else ""))

    def stream_regeln(self, muster):
        """Every rule of a Stream repository this bootstrap makes (Spec 48 section 2, E23.22): main right after the teams it
        names, the pattern rules (muster) after konten, whose pin account Forgejo would drop from the list without its
        right, each a second apart. Forgejo applies the oldest pattern that matches; no rule is ever deleted to get that
        order, and an order only a delete could repair stops the run."""
        for repo, r in self.e.get("weitere_repositories", {}).items():
            if not eigener_stream(r) or not self.vorhanden(repo):
                continue
            path = f"/repos/{repo}/branch_protections"
            soll = [w for w in stream_regeln(self.e, repo) if (w["rule_name"] != BRANCH) == muster]
            stand = lambda: {x["rule_name"]: x for x in self.liste(path)}  # noqa: E731
            have, geschrieben = stand(), False
            for want in soll:
                cur = have.get(want["rule_name"])
                if cur is not None and gleich(cur, want):
                    continue
                if cur is not None:
                    self.schreibe("PATCH", f"{path}/{urllib.parse.quote(want['rule_name'], safe='')}", want)
                else:
                    if muster and not self.dry:
                        pause()
                    self.schreibe("POST", path, want)
                geschrieben = True
            if self.dry and geschrieben:
                continue
            if geschrieben:  # Forgejo drops a team without a right on the repository silently
                have = stand()
            bad = [w["rule_name"] for w in soll if not gleich(have.get(w["rule_name"], {}), w)]
            if bad:
                raise Fehler(f"rules of {repo} not as requested: " + ", ".join(bad))
            zeiten = [have[w["rule_name"]]["created_at"] for w in soll]
            if not all(a < b for a, b in zip(zeiten, zeiten[1:])):
                raise Fehler(f"pattern rules of {repo} are not in the order {', '.join(w['rule_name'] for w in soll)}, and this bootstrap deletes no rule there to repair it")

    def tagregel(self):
        """The one tag rule * of the context repository made here (Spec 29): only its lead_teams tag; Forgejo refuses a rule that allows nobody."""
        for repo, r in self.e.get("weitere_repositories", {}).items():
            if not kontext_repo(r) or not self.vorhanden(repo):
                continue
            path, want = f"/repos/{repo}/tag_protections", {"name_pattern": "*", "whitelist_usernames": [], "whitelist_teams": sorted(r["lead_teams"])}
            regel = lambda: next((t for t in self.lies(path) or [] if t.get("name_pattern") == "*"), None)  # noqa: E731
            cur = regel()
            if cur is not None and gleich(cur, want):
                continue
            self.schreibe(*(("PATCH", f"{path}/{cur['id']}") if cur else ("POST", path)), want)
            if not self.dry and not gleich(regel() or {}, want):  # Forgejo drops a team without a right on the repository silently
                raise Fehler(f"tag rule of {repo} not as requested")

    def startdateien(self):
        """The first state of main of a Stream repository (startdateien, Spec 48 section 2, E23.173): the check contract and the
        declared analysis under .fabrik/, which the checks read from main and which no Gate path writes (class 2, not a candidate
        of the bau passage). Only the missing files, in one commit, and only while main holds nothing but the commit Forgejo made
        with the repository; a file on main is the Stream's and never compared or written again. main is closed for everyone,
        so for exactly that commit the run lets its own admin account push there and closes main again, also when the commit fails."""
        for repo, r in self.e.get("weitere_repositories", {}).items():
            if "startdateien" not in r or not self.vorhanden(repo):
                continue
            dateien = startdateien(r["startdateien"])
            inhalt = lambda p: self.lies(f"/repos/{repo}/contents/{urllib.parse.quote(p)}?ref={BRANCH}")  # noqa: E731
            fehlt = [p for p in dateien if inhalt(p) is None]
            if not fehlt:
                continue
            commits = self.lies(f"/repos/{repo}/commits?sha={BRANCH}&limit=2&stat=false&verification=false&files=false")
            # None in a dry run is the repository it would make; in a run, a main Forgejo shows no commit of opens nothing.
            if commits is None and not self.dry or commits is not None and len(commits) != 1:
                self.offen.append(f"{repo} {' '.join(fehlt)}")
                stand = "which shows no commit" if commits is None else "which holds more than its first commit"
                print(f"open: {repo} {' '.join(fehlt)}: missing on {BRANCH}, {stand}; nothing written there")
                continue
            admin = (self.lies("/user") or {}).get("login")
            if not isinstance(admin, str) or not admin:
                raise Fehler("the admin account of this run has no login")
            regel, want = f"/repos/{repo}/branch_protections/{BRANCH}", next(w for w in stream_regeln(self.e, repo) if w["rule_name"] == BRANCH)
            body = {"branch": BRANCH, "message": f"chore: first state of {repo}\n\nTask: {self.factory}/{LABELS['fabrik.example.org/task']}\nAgent: {LABELS['fabrik.example.org/agent']}\n",
                    "files": [{"operation": "create", "path": p, "content": base64.b64encode(dateien[p]).decode()} for p in fehlt]}
            self.schreibe("PATCH", regel, {"enable_push": True, "enable_push_whitelist": True, "push_whitelist_usernames": [admin], "push_whitelist_teams": []})
            try:
                self.schreibe("POST", f"/repos/{repo}/contents", body)
            finally:
                # The caller must see a main left open: only the admin account of this run may push there until a run closes it.
                offen = f"open: {BRANCH} of {repo} stays open for pushes of the admin account {admin} of this run until the next run closes it"
                try:
                    self.schreibe("PATCH", regel, want)
                    zu = self.dry or gleich(self.lies(regel) or {}, want)
                except Fehler as err:
                    raise Fehler(f"{err}; {offen}")
                if not zu:
                    raise Fehler(f"main of {repo} is not closed again after its first state; {offen}")
            if not self.dry and any(inhalt(p) is None for p in fehlt):
                raise Fehler(f"first state of {repo} not on {BRANCH}")

    def labels(self):
        """The labels of the Task Bridge in a Stream repository (E23.206), as forgejo-referenz makes them for pilot/referenz:
        a missing one is made, an existing one is the Stream's and never compared or changed."""
        for repo, r in self.e.get("weitere_repositories", {}).items():
            if not eigener_stream(r) or kontext_repo(r) or not self.vorhanden(repo):
                continue
            path = f"/repos/{repo}/labels"
            # An admin token without an issue scope (README "Start") is open, not a failure: root_push.sh runs this to restore main.
            if self.api.request("GET", f"{path}?limit=1&page=1")[0] == 403:
                self.offen.append(f"{repo} labels")
                print(f"open: {repo} labels: the admin token may not read labels (scope write:issue missing); nothing written there")
                continue
            have = {x["name"] for x in self.liste(path)}
            for name in STREAM_LABELS:
                if name not in have:
                    self.schreibe("POST", f"/repos/{repo}/labels", {"name": name, "color": LABEL_FARBE})

    def token(self, name, k):
        a = k["ablage"]
        if self.umg.ablage_da(a) and not self.rotate:
            return
        if not self.umg.ablage_bereit(a):  # a token without a place to go would be lost, it is shown only once
            self.offen.append(name)
            print(f"open: {name}: ablage not ready, no token issued; run again when it exists")
            return
        print(("plan: " if self.dry else "") + f"token for {name} -> {a['art']}")
        if self.dry:
            return
        wert = self.umg.token_ausstellen(name, k["scopes"])
        if not TOKEN.fullmatch(wert):
            raise Fehler(f"no token issued for {name}")
        try:
            self.umg.ablegen(a, name, wert, k.get("repository"))
        except Fehler as err:
            raise Fehler(f"{err}; open: the token of {name} named in the output is valid in Forgejo and stored nowhere, revoke it there")

    def githooks(self):
        """Saat (Spec 51, AK-51-10): the post-receive hook spools a bundle per push; its content is the input's file.
        The pre-receive hook refuses every push of bau-status (Spec 48 section 2, AK-48-109)."""
        for name, datei in (("post-receive", self.e["post_receive"]), ("pre-receive", PRE_RECEIVE)):
            want, path = (HERE / datei).read_text(), f"/repos/{self.org}/{self.repo}/hooks/git/{name}"
            try:
                cur = self.lies(path)
            except Fehler as err:  # Forgejo answers 403 while git hooks are off
                raise Fehler(f"{err}; git hooks need [security] DISABLE_GIT_HOOKS = false (infra/zentrale)")
            if ((cur or {}).get("content") or "").replace("\r", "") == want:
                continue
            self.schreibe("PATCH", path, {"content": want})
            if not self.dry and ((self.lies(path) or {}).get("content") or "").replace("\r", "") != want:
                raise Fehler(f"{name} hook not as requested")

    def webhook(self):
        """ci-bridge (Spec 48 section 5.2): one hook per repository for push and pull_request, signed with a secret only that
        repository's Secret holds; the bridge's account may write statuses there."""
        w = self.e["ci_bridge"]
        for repo, secret_name in w["repositories"].items():
            if not self.vorhanden(repo):
                continue
            if repo != f"{self.org}/{self.repo}":
                perm = self.lies(f"/repos/{repo}/collaborators/{w['konto']}/permission")
                if (perm or {}).get("permission") != "write":
                    self.schreibe("PUT", f"/repos/{repo}/collaborators/{w['konto']}", {"permission": "write"})
            self.hook(repo, {"art": "secret", "namespace": w["namespace"], "name": secret_name})

    def hook(self, repo, a):
        w, path = self.e["ci_bridge"], f"/repos/{repo}/hooks"
        want = {"type": "forgejo", "active": True, "events": ["pull_request", "push"], "branch_filter": "*"}
        cur = next((h for h in self.liste(path) if (h.get("config") or {}).get("url") == w["url"]), None)
        da = self.umg.ablage_da(a)
        # Forgejo answers `pull_request` as the whole family of pull_request_* events, so the declared events are a subset of the read-back.
        if cur is not None and da and all(cur.get(k) == v for k, v in want.items() if k != "events") and set(want["events"]) <= set(cur.get("events") or []):
            return
        if not self.umg.ablage_bereit(a):
            self.offen.append(a["name"])
            print(f"open: {a['name']}: namespace {a['namespace']} missing, no webhook; run again when it exists")
            return
        methode, ziel = ("POST", path) if cur is None else ("PATCH", f"{path}/{cur['id']}")
        if self.dry:
            self.schreibe(methode, ziel)
            return
        # An existing secret is kept, so the running bridge keeps verifying; a new one is stored before Forgejo knows it.
        if da:
            geheim = self.umg.secret(a["namespace"], a["name"], "token")
        else:
            geheim = secrets.token_hex(32)
            self.umg.ablegen(a, "ci-bridge", geheim)
        self.schreibe(methode, ziel, dict(want, config={"url": w["url"], "content_type": "json", "secret": geheim}))

    def entfernen(self):
        """Withdraws exactly the accounts of entfernt (E-255 point 1) and reports every other technical account the input does not name as open.
        Never with purge: a user who still owns a repository or belongs to an organisation is refused before the first delete."""
        ziele = []
        for name in self.e.get("entfernt", []):
            u = self.lies(f"/users/{name}")
            if u is None:  # already gone
                continue
            if u.get("is_admin"):
                raise Fehler(f"account {name} in entfernt is an admin and is not deleted")
            ziele.append(name)
        hindernisse = []
        for name in ziele:
            for was, path in (("owns repository", f"/users/{name}/repos"), ("belongs to organisation", f"/users/{name}/orgs")):
                hindernisse += [f"{name} {was} {x.get('full_name') or x.get('username')}" for x in self.liste(path)]
        if hindernisse:
            raise Fehler("accounts in entfernt cannot be deleted without purge, nothing deleted: " + "; ".join(hindernisse))
        for name in ziele:
            try:
                self.schreibe("DELETE", f"/admin/users/{name}")
            except Fehler as err:
                raise Fehler(f"{err}; account {name} in entfernt was refused by Forgejo and nothing was purged")
        # shortcut: a technical account is told by its synthetic address, an account of another seeder shows as open on every run.
        bekannt = {*self.e["konten"], *self.e.get("entfernt", []), self.e["ci_bridge"]["konto"]}
        for u in self.liste("/admin/users"):
            name = u.get("login")
            if str(u.get("email")).endswith("@fabrik.invalid") and not u.get("is_admin") and name not in bekannt:
                self.offen.append(name)
                print(f"open: {name}: account is neither in konten nor in entfernt, it stays")

    def projektraeume(self):
        """Reconciles declared ProjectSpace organisations, private repositories, four separated Space teams without
        Owners grants, repo.packages capped at read, optional member reconciliation preserving OIDC members when
        omitted, and main branch protection (Spec 64, AK-64-12, INV-4, INV-9)."""
        raeume = self.e.get("projektraeume") or {}
        if not raeume:
            return
        bootstrap_user = None
        org_stand = {}
        repo_stand = {}
        # Preflight every pre-existing sp-* organisation fail-closed before issuing any write (Spec 64 D7, INV-4).
        for org, sp in sorted(raeume.items()):
            o = self.lies(f"/orgs/{org}")
            org_stand[org] = o
            if o is None:
                continue
            if bootstrap_user is None:
                bootstrap_user = (self.lies("/user") or {}).get("login") or ""
            existing_teams = {t["name"]: t for t in self.liste(f"/orgs/{org}/teams")}
            owners_team = existing_teams.get(OWNERS)
            if owners_team is None:
                raise Fehler(f"projektraeume.{org}: built-in {OWNERS} team missing")
            allowed_owners = {bootstrap_user} if bootstrap_user else set()
            owners_members = {u["login"] for u in self.liste(f"/teams/{owners_team['id']}/members")}
            unexpected = sorted(owners_members - allowed_owners)
            if unexpected:
                raise Fehler(f"projektraeume.{org}: unexpected {OWNERS} member(s) {', '.join(unexpected)}")
            unmarked = sorted(
                name for name, t in existing_teams.items()
                if name != OWNERS and not (t.get("description") or "").startswith(MARKE)
            )
            if unmarked:
                raise Fehler(f"projektraeume.{org}: unexpected unmarked team(s) {', '.join(unmarked)}")
            if self.liste(f"/orgs/{org}/hooks"):
                raise Fehler(f"projektraeume.{org}: unexpected organisation webhook(s) present")
            for repo_name in sp["repositories"]:
                full = f"{org}/{repo_name}"
                r = self.lies(f"/repos/{full}")
                repo_stand[full] = r
                if r is None:
                    continue
                if self.liste(f"/repos/{full}/collaborators"):
                    raise Fehler(f"projektraeume.{org}: unexpected outside collaborator(s) on {full}")
                if self.liste(f"/repos/{full}/keys"):
                    raise Fehler(f"projektraeume.{org}: unexpected deploy key(s) on {full}")
                if self.liste(f"/repos/{full}/hooks"):
                    raise Fehler(f"projektraeume.{org}: unexpected repository webhook(s) on {full}")

        for org, sp in sorted(raeume.items()):
            o = org_stand[org]
            if o is not None:
                if o.get("visibility") != "private":
                    self.schreibe("PATCH", f"/orgs/{org}", {"visibility": "private"})
            else:
                self.schreibe("POST", "/orgs", {"username": org, "full_name": org, "visibility": "private"})

            for repo_name in sp["repositories"]:
                full = f"{org}/{repo_name}"
                r = repo_stand[full] if full in repo_stand else self.lies(f"/repos/{full}")
                if r is None:
                    self.schreibe("POST", f"/orgs/{org}/repos", {"name": repo_name, "private": True, "default_branch": BRANCH, "auto_init": True})
                elif not r.get("private"):
                    self.schreibe("PATCH", f"/repos/{full}", {"private": True})

            have = {t["name"]: t for t in self.liste(f"/orgs/{org}/teams")}
            created_any = False
            for team_name, t in sorted(sp["teams"].items()):
                # Package publishing flows strictly through the Broker Digest-Publish Gate (never direct repo.packages write).
                units_map = {u: ("read" if u == "repo.packages" else t["recht"]) for u in UNITS}
                body = {
                    "name": team_name,
                    "description": MARKE + t["gruppe"],
                    "permission": t["recht"],
                    "includes_all_repositories": False,
                    "can_create_org_repo": False,
                    "units_map": units_map,
                }
                cur = have.get(team_name)
                if cur is None:
                    self.schreibe("POST", f"/orgs/{org}/teams", body)
                    created_any = True
                elif any(cur.get(k) != body[k] for k in ("description", "permission", "includes_all_repositories", "can_create_org_repo", "units_map")):
                    self.schreibe("PATCH", f"/teams/{cur['id']}", body)
            if created_any and not self.dry:
                have = {t["name"]: t for t in self.liste(f"/orgs/{org}/teams")}

            want_repos = {f"{org}/{r}" for r in sp["repositories"]}
            mitglieder = sp.get("mitglieder")
            for team_name in sorted(sp["teams"]):
                cur = have.get(team_name)
                have_repos = set() if cur is None else {r["full_name"] for r in self.liste(f"/teams/{cur['id']}/repos")}
                for full in sorted(want_repos - have_repos):
                    self.schreibe("PUT", f"/repos/{full}/teams/{team_name}")
                for extra in sorted(have_repos - want_repos):
                    self.schreibe("DELETE", f"/repos/{extra}/teams/{team_name}")
                # Only reconcile team members when explicitly declared for this team; omitting mitglieder preserves OIDC members.
                if cur is not None and mitglieder is not None and team_name in mitglieder:
                    want_members = set(mitglieder[team_name])
                    have_members = {u["login"] for u in self.liste(f"/teams/{cur['id']}/members")}
                    for user in sorted(want_members - have_members):
                        self.schreibe("PUT", f"/teams/{cur['id']}/members/{user}")
                    for extra_user in sorted(have_members - want_members):
                        self.schreibe("DELETE", f"/teams/{cur['id']}/members/{extra_user}")

            for team_name, cur in sorted(have.items()):
                if team_name != OWNERS and team_name not in sp["teams"] and (cur.get("description") or "").startswith(MARKE):
                    self.schreibe("DELETE", f"/teams/{cur['id']}")

            review_merge = sorted(
                t for t in ("technisches-eigentum", "space-lead")
                if t in sp["teams"] and sp["teams"][t]["recht"] == "write"
            )
            if not review_merge:
                review_merge = sorted(t for t, v in sp["teams"].items() if v["recht"] == "write" and t != "space-reader")
            want_rule = {
                "rule_name": BRANCH,
                "enable_push": False,
                "enable_push_whitelist": False,
                "push_whitelist_usernames": [],
                "push_whitelist_teams": [],
                "apply_to_admins": True,
                "enable_merge_whitelist": True,
                "merge_whitelist_usernames": [],
                "merge_whitelist_teams": review_merge,
                "required_approvals": 1,
                "enable_approvals_whitelist": True,
                "approvals_whitelist_username": [],
                "approvals_whitelist_teams": review_merge,
                "block_on_rejected_reviews": True,
                "dismiss_stale_approvals": True,
            }
            for repo_name in sp["repositories"]:
                full = f"{org}/{repo_name}"
                path = f"/repos/{full}/branch_protections"
                cur = self.lies(f"{path}/{BRANCH}")
                if cur is None:
                    self.schreibe("POST", path, want_rule)
                elif not gleich(cur, want_rule):
                    self.schreibe("PATCH", f"{path}/{BRANCH}", want_rule)
                else:
                    continue
                if not self.dry and not gleich(self.lies(f"{path}/{BRANCH}") or {}, want_rule):
                    raise Fehler(f"protection of {full} {BRANCH} not as requested")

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
                "message": f"chore: first state of {repo}\n\nTask: {self.factory}/{LABELS['fabrik.example.org/task']}\nAgent: {LABELS['fabrik.example.org/agent']}\n",
                "content": base64.b64encode(TOMBSTONES).decode()})
        # Nobody pushes to main, admins included. The controller's status is required once main holds installation.yaml:
        # before that no controller runs to write it, so the first pull request (installation.yaml) merges by review alone and
        # the next run of this step adds the requirement (tools/ausrollen/ausserhalb-iac.md, A5.2).
        installiert = self.lies(f"/repos/{repo}/contents/installation.yaml?ref={BRANCH}") is not None
        self.schutz({"rule_name": BRANCH, "enable_push": False, "enable_push_whitelist": False, "apply_to_admins": True,
                     "enable_status_check": installiert, "status_check_contexts": [e["status"]] if installiert else []})
        self.schicht_team(repo)
        # Argo CD's read access: a technical account with read on this one repository, its token in the container
        # infra/external-secrets made; the release zentrale brings it to Argo CD's namespace.
        for name, k in e["konten"].items():
            if not self.dry and not self.umg.ablage_bereit(k["ablage"]):
                raise Fehler(f"{k['ablage']['name']}: no container in Secrets Manager for the token of {name}; apply infra/external-secrets first")
        if self.rotate:
            # Forgejo deletes a token only with basic auth, which is off (routers/api/v1/api.go, /users/{username}/tokens/{id});
            # deleting the account takes all of its tokens, and konten() makes it again with one new token.
            for name in e["konten"]:
                u = self.lies(f"/users/{name}")
                if u is not None and u.get("is_admin"):
                    raise Fehler(f"technical account {name} must not be an admin")
                if u is not None:
                    self.schreibe("DELETE", f"/admin/users/{name}")
        self.konten()
        self.schicht_hook(repo)

    def schicht_team(self, repo):
        """The team the Forgejo login maps the Keycloak group /forgejo to (templates/forgejo.yaml of infra/zentrale): write on
        code and pull requests of the declaration repository and nothing else. Other teams of the organisation are left alone."""
        name, t = SCHICHT_TEAM, {"gruppe": "/forgejo", "recht": "write", "einheiten": ["repo.code", "repo.pulls"], "repository": repo}
        body, cur = team_koerper(name, t), {x["name"]: x for x in self.liste(f"/orgs/{self.org}/teams")}.get(name)
        if cur is None:
            self.schreibe("POST", f"/orgs/{self.org}/teams", body)
            cur = None if self.dry else {x["name"]: x for x in self.liste(f"/orgs/{self.org}/teams")}.get(name)
        elif any(cur.get(k) != body[k] for k in ("permission", "includes_all_repositories", "units_map")):
            self.schreibe("PATCH", f"/teams/{cur['id']}", body)
        self.team_repository(name, cur, repo)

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
        self.schreibe(methode, ziel, dict(want, events=events, config={"url": e["webhook"], "content_type": "json", "secret": geheim}))

    def lauf(self):
        self.organisation()
        self.repository()
        self.teams(True)  # before schutz: Forgejo refuses a rule that names a team it does not have
        self.schutz()
        self.weitere()  # after the protection of main, which every run must restore
        self.teams(False)  # after weitere: a team of a repository this run makes
        self.stream_regeln(False)  # main of a Stream repository closes before anything below can fail
        self.tagregel()  # after teams(False): it names the lead teams
        self.startdateien()  # after main has its rule: it opens main for its one commit and closes it with that rule
        self.labels()
        self.fremde_teams()  # after main of the Stream repository: the team gets a repository whose main is closed
        self.regelfelder()
        self.konten()
        self.stream_regeln(True)  # after konten: Forgejo drops a pusher that has no right on the repository yet
        self.zweigregeln()  # after konten: Forgejo drops a pusher that has no right on the repository yet
        self.githooks()
        self.webhook()
        self.projektraeume()
        self.entfernen()  # last: a refused delete must not keep the run from restoring the protection of main (root_push.sh)


def verbindung(text):
    host, _, port = text.rpartition(":")
    if host not in ("127.0.0.1", "localhost", "::1") or not port.isdigit():
        raise Eingabefehler("--connect must be a loopback port-forward")
    return host, int(port)


@contextlib.contextmanager
def weiterleitung(installation):
    """Own port-forward to the Forgejo of installation on a free local port (review 18.11., B1): never the fixed port a person may
    hold open for another Cell."""
    starte = subprocess.Popen  # a process, no file: the source test refuses any file read of this script (Invariant 3)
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
            raise Fehler(f"kubectl port-forward to the Forgejo of the Cell did not start: {zeile[:200]}")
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
    p.add_argument("--eingabe")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--rotate", action="store_true", help="new tokens and webhook key for the layer's part (docs/SPEC.md 6.8)")
    p.add_argument("--connect")
    p.add_argument("cell", nargs="?")
    a = p.parse_args(argv)
    try:
        if a.cell is not None and installation(a.cell) is None:
            raise Eingabefehler(f"{a.cell} is not a permanent Cell of infra/installationen")
        spec = installation(a.cell) if a.cell else None
        schicht = bool(spec and "git" in spec and not a.eingabe)
        if a.rotate and not schicht:
            raise Eingabefehler("--rotate is for the layer's part of an installation with spec.git only")
        try:
            if schicht:
                e = schicht_eingabe(a.cell, spec)
            else:
                pfad = a.eingabe or (HERE.parents[1] / installationen.eingabe("infra/forgejo-bau", a.cell) if a.cell else HERE / "eingabe.json")
                e = pruefe(json.loads(pathlib.Path(pfad).read_text()), a.cell)
        except (OSError, ValueError, KeyError) as err:
            raise Eingabefehler(f"input unreadable: {type(err).__name__}")
        eigene = a.cell and not a.connect and api is None
        connect = None if eigene else verbindung(a.connect or f"127.0.0.1:{PORT}")
        with weiterleitung(e["installation"]) if eigene else contextlib.nullcontext(connect) as connect:
            umgebung = umgebung or Kube(e["installation"], f"https://{HOST}:{PORT}/{e['organisation']}/{e['repository']}.git", factory_von(e["installation"]))
            api = api or Forgejo(umgebung.secret(*ADMIN), umgebung.secret(*CA), connect)
            b = Bootstrap(e, api, umgebung, a.dry_run, a.rotate)
            b.schicht() if schicht else b.lauf()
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
