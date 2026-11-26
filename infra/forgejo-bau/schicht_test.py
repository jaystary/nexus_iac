#!/usr/bin/env python3
"""The layer's part of bootstrap.py against a Forgejo that only remembers: the seed before the rule of main, the status
required once main holds installation.yaml, the team of /forgejo (plus headless probeUser membership), Argo CD's reading
account and the controller's Git status account with their tokens in Secrets Manager, the webhook signed with the key of
Secrets Manager (including Forgejo 15.0.11's PATCH ignoring config.secret, replacement via POST + test-delivery proof +
DELETE, and fail-closed planted-fault tests), repairs of drift, failures of Secrets Manager, a second run that writes
nothing, stale-token revocation on re-issue, and rotation. Standard library only."""
import base64
import copy
import hashlib
import hmac
import importlib.util
import io
import json
import pathlib
import subprocess
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("bootstrap", HERE / "bootstrap.py")
bootstrap = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bootstrap)


def _public_hook(body, hook_id):
    """Forgejo 15.0.11 ToHook representation: omits config.secret."""
    cfg = dict(body.get("config") or {})
    cfg.pop("secret", None)
    out = copy.deepcopy(body)
    out["config"] = cfg
    out["id"] = hook_id
    return out


class Forgejo:
    def __init__(self, null_empty_lists=False):
        self.da, self.writes, self.listen, self.tokens, self.fehlt_bei = {}, [], {}, {}, None
        self.null_empty_lists = null_empty_lists
        self.hook_secrets = {}
        self._next_hook_id = 1
        self.umgebung = None
        # Planted-fault switches for negative verification tests.
        self.force_hook_secret = None
        self.drop_test_deliveries = False
        self.test_status = 204
        self.delete_hook_status = None
        self.reject_duplicate_hook_status = None
        self.reject_duplicate_hook_message = None

    def _rule_store(self, body):
        if not self.null_empty_lists:
            return body
        return {k: (None if isinstance(v, list) and not v else v) for k, v in body.items()}

    def _deliver_test(self, hook_id):
        if self.drop_test_deliveries or self.umgebung is None:
            return
        secret = self.hook_secrets.get(hook_id, "")
        payload = json.dumps({"ref": "refs/heads/main", "hook_id": hook_id}, sort_keys=True).encode("utf-8")
        sig = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest() if secret else ""
        self.umgebung.receive_webhook(payload, sig)

    def request(self, method, path, body=None, token=None):
        path = path.split("?")[0]
        if token is not None:  # a call with a stored token: enforces Forgejo 15 scopes and collaborator access
            if token not in self.tokens:
                return 401, None
            user, scopes = self.tokens[token]
            if path == "/user":
                if not ({"read:user", "write:user"} & set(scopes)):
                    return 403, {"message": "token does not have at least one of required scope(s): [read:user]"}
                return 200, {"login": user}
            teile = path.split("/")
            if method == "GET" and len(teile) == 4 and teile[1] == "repos":
                if not ({"read:repository", "write:repository"} & set(scopes)):
                    return 403, {"message": "token does not have at least one of required scope(s): [read:repository]"}
                if path not in self.da or f"{path}/collaborators/{user}/permission" not in self.da:
                    return 404, None
                return 200, self.da[path]
            return 403, None
        if self.fehlt_bei == (method, path):
            raise SystemExit("crash")
        teile = path.split("/")
        if method == "GET":
            if len(teile) == 4 and teile[1] == "users" and teile[3] == "tokens":  # Forgejo 15 lists a user's tokens to an admin
                return 200, [{"id": i, "name": f"t{i}", "token_last_eight": tok[-8:], "scopes": list(scopes)}
                             for i, (tok, (user, scopes)) in enumerate(self.tokens.items()) if user == teile[2]]
            if len(teile) == 6 and teile[1] == "repos" and teile[4] == "hooks" and teile[5].isdigit():
                base = "/".join(teile[:-1])
                hit = next((h for h in self.listen.get(base, []) if h["id"] == int(teile[5])), None)
                return (200, copy.deepcopy(hit)) if hit is not None else (404, None)
            if path in self.listen:
                return 200, copy.deepcopy(self.listen[path])
            return (200, copy.deepcopy(self.da[path])) if path in self.da else (404, None)
        self.writes.append((method, path, copy.deepcopy(body)))
        if path == "/orgs":
            self.da[f"/orgs/{body['username']}"] = body
        elif path.endswith("/repos") and teile[1] == "orgs":
            self.da[f"/repos/{teile[2]}/{body['name']}"] = dict(body, full_name=f"{teile[2]}/{body['name']}")
        elif method == "PATCH" and teile[1] == "repos" and len(teile) == 4:
            self.da[path].update(body)
        elif path.endswith("/contents/tombstones.yaml"):
            self.da[f"/repos/{teile[2]}/{teile[3]}/branches/main"] = {"name": "main"}
            self.da[f"/repos/{teile[2]}/{teile[3]}/contents/tombstones.yaml"] = body
        elif path.endswith("/branch_protections"):
            self.da[f"{path}/{body['rule_name']}"] = self._rule_store(body)
        elif "/branch_protections/" in path:
            self.da[path] = self._rule_store(body)
        elif method == "POST" and path.endswith("/hooks"):
            url = (body.get("config") or {}).get("url")
            if self.reject_duplicate_hook_status is not None and any((h.get("config") or {}).get("url") == url for h in self.listen.get(path, [])):
                resp = {"message": self.reject_duplicate_hook_message} if self.reject_duplicate_hook_message else None
                return self.reject_duplicate_hook_status, resp
            hook_id = self._next_hook_id
            self._next_hook_id += 1
            stored_secret = (body.get("config") or {}).get("secret", "")
            if self.force_hook_secret is not None:
                stored_secret = self.force_hook_secret
            self.hook_secrets[hook_id] = stored_secret
            pub = _public_hook(body, hook_id)
            self.listen.setdefault(path, []).append(pub)
            return 201, copy.deepcopy(pub)
        elif method == "POST" and len(teile) == 7 and teile[1] == "repos" and teile[4] == "hooks" and teile[6] == "tests":
            base = "/".join(teile[:-2])
            hook_id = int(teile[5])
            if not any(h["id"] == hook_id for h in self.listen.get(base, [])):
                return 404, None
            if self.test_status != 204:
                return self.test_status, None
            self._deliver_test(hook_id)
            return 204, None
        elif method == "DELETE" and len(teile) == 6 and teile[1] == "repos" and teile[4] == "hooks":
            if self.delete_hook_status is not None:
                return self.delete_hook_status, None
            base = "/".join(teile[:-1])
            hook_id = int(teile[5])
            hooks = self.listen.get(base, [])
            kept = [h for h in hooks if h["id"] != hook_id]
            if len(kept) == len(hooks):
                return 404, None
            self.listen[base] = kept
            self.hook_secrets.pop(hook_id, None)
            return 204, None
        elif method == "PATCH" and len(teile) == 6 and teile[1] == "repos" and teile[4] == "hooks":
            # Faithfully model Forgejo 15.0.11 editHook: ignores config.secret completely.
            base = "/".join(teile[:-1])
            hook_id = int(teile[5])
            hook = next(h for h in self.listen[base] if h["id"] == hook_id)
            cfg = dict(hook["config"])
            for k in ("url", "content_type"):
                if k in (body.get("config") or {}):
                    cfg[k] = body["config"][k]
            for k in ("active", "branch_filter", "events"):
                if k in body:
                    hook[k] = copy.deepcopy(body[k])
            hook["config"] = cfg
            return 200, copy.deepcopy(hook)
        elif method == "POST" and len(teile) == 5 and teile[1] == "repos" and teile[4] == "labels":
            labels = self.listen.setdefault(path, [])
            labels.append(dict(body, id=len(labels) + 1, color=body["color"].lstrip("#")))  # Forgejo answers without #
        elif method == "PATCH" and len(teile) == 6 and teile[1] == "repos" and teile[4] == "labels":
            label = next(x for x in self.listen["/".join(teile[:-1])] if x["id"] == int(teile[5]))
            label.update(body, color=body["color"].lstrip("#"))
        elif path.endswith("/teams") and teile[1] == "orgs":
            self.listen.setdefault(path, []).append(dict(body, id=7))
        elif teile[1] == "repos" and teile[4] == "teams":
            self.listen.setdefault("/teams/7/repos", []).append({"full_name": f"{teile[2]}/{teile[3]}"})
        elif method == "PUT" and len(teile) == 5 and teile[1] == "teams" and teile[3] == "members":
            self.da[path] = {"login": teile[4]}
            return 204, None
        elif method == "DELETE" and path.startswith("/admin/users/"):
            self.da = {k: v for k, v in self.da.items() if k != f"/users/{teile[3]}" and f"/collaborators/{teile[3]}/" not in k}
            self.tokens = {t: info for t, info in self.tokens.items() if info[0] != teile[3]}
        elif path == "/admin/users":
            self.da[f"/users/{body['username']}"] = {"login": body["username"], "id": len(self.writes) + 10}
        elif "/collaborators/" in path:
            self.da[f"{path}/permission"] = {"permission": body["permission"]}
        return 201, None


def _make_pod(name="workspace-controller-0", started_at="2026-11-25T09:05:00Z", ready=True,
              phase="Running", deleting=False, containers=("workspace-controller",)):
    meta = {"name": name}
    if deleting:
        meta["deletionTimestamp"] = "2026-11-25T09:10:00Z"
    return {
        "metadata": meta,
        "spec": {"containers": [{"name": c} for c in containers]},
        "status": {
            "phase": phase,
            "conditions": [{"type": "Ready", "status": "True" if ready else "False"}],
            "containerStatuses": [
                {"name": c, "ready": ready, "state": {"running": {"startedAt": started_at}} if phase == "Running" else {}}
                for c in containers
            ],
        },
    }


class Umgebung:
    def __init__(self, antwort=None, container=True, missing_container=None):
        self.antwort = antwort if antwort is not None else {"SecretString": json.dumps({"current": "k" * 40})}
        self.container, self.missing_container = container, missing_container
        self.abgelegt, self.asked, self.api, self.ablegen_scheitert, self.scopes = {}, None, None, False, {}
        self.ausgestellt = 0
        # Optional live workspace-controller simulation (not deployed by default = A5.2 before A6.4).
        self.deployed = False
        self.pods = []
        self.k8s_webhook_key = None
        self.k8s_webhook_mtime = None
        self.in_memory_key = None
        self.logs = {}
        self._log_seq = 1
        self.log_calls = []
        self.kubectl_calls = []
        self.delivery_pod_index = 0
        self.fail_log_reads = 0
        self.force_error_code = None
        self.force_secret_slot = None

    def set_controller(self, in_memory_key, k8s_key=None, secret_mtime="2026-11-25T09:00:00Z",
                       pods=None, log_container="workspace-controller", deployed=True):
        self.deployed = deployed
        self.in_memory_key = in_memory_key
        self.k8s_webhook_key = in_memory_key if k8s_key is None else k8s_key
        self.k8s_webhook_mtime = bootstrap._parse_rfc3339(secret_mtime) if isinstance(secret_mtime, str) else secret_mtime
        self.pods = [_make_pod()] if pods is None else list(pods)
        self._log_container = log_container
        for pod in self.pods:
            pname = pod["metadata"]["name"]
            for c in pod["spec"]["containers"]:
                self.logs.setdefault((pname, c["name"]), [])

    def append_log(self, pod_name, container_name, text, ts=None):
        if ts is None:
            sec = self._log_seq
            self._log_seq += 1
            ts = f"2026-11-25T09:30:{sec:02d}.123456789Z"
        self.logs.setdefault((pod_name, container_name), []).append(f"{ts} {text}")

    def receive_webhook(self, payload, signature_hex):
        """Emit real workspace-controller flattened tracing-subscriber JSON (event, error_code, secret_slot)."""
        if not self.pods or self.in_memory_key is None:
            return
        pod_name = self.pods[self.delivery_pod_index]["metadata"]["name"]
        cname = getattr(self, "_log_container", "workspace-controller")
        if self.force_error_code is not None:
            line = json.dumps({"level": "WARN", "event": "webhook_hmac_rejected", "error_code": self.force_error_code,
                               "task_id": "local/operational", "target": "workspace_controller::git::webhook"})
        elif self.force_secret_slot is not None:
            rec = {"level": "INFO", "event": "webhook_authenticated",
                   "task_id": "local/operational", "target": "workspace_controller::git::webhook"}
            if self.force_secret_slot != "<missing>":
                rec["secret_slot"] = self.force_secret_slot
            line = json.dumps(rec)
        elif not signature_hex:
            line = json.dumps({"level": "WARN", "event": "webhook_hmac_rejected", "error_code": "webhook-signature-missing",
                               "task_id": "local/operational", "target": "workspace_controller::git::webhook"})
        else:
            want = hmac.new(self.in_memory_key.encode("utf-8"), payload, hashlib.sha256).hexdigest()
            if hmac.compare_digest(signature_hex, want):
                line = json.dumps({"level": "INFO", "event": "webhook_authenticated", "secret_slot": "current",
                                   "task_id": "local/operational", "target": "workspace_controller::git::webhook"})
            else:
                line = json.dumps({"level": "WARN", "event": "webhook_hmac_rejected", "error_code": "webhook-signature-invalid",
                                   "task_id": "local/operational", "target": "workspace_controller::git::webhook"})
        self.append_log(pod_name, cname, line)

    def sm(self, verb, name, eingabe=None):
        self.asked = (verb, name)
        if self.antwort == "fehlt":
            return types.SimpleNamespace(returncode=254, stdout="", stderr="ResourceNotFoundException")
        return types.SimpleNamespace(returncode=0, stdout=json.dumps(self.antwort), stderr="")

    def ablage_bereit(self, a):
        if self.missing_container is not None and a["name"].endswith(self.missing_container):
            return False
        return self.container

    def ablage_da(self, a):
        return a["name"] in self.abgelegt

    def wert(self, a):
        return self.abgelegt.get(a["name"])

    @staticmethod
    def _forgejo_normalize_scopes(scopes):
        """Mirror Forgejo AccessTokenScope.Normalize(): write:<cat> implies and drops read:<cat>."""
        writes = {s.split(":", 1)[1] for s in scopes if s.startswith("write:")}
        return tuple(sorted({s for s in scopes if not (s.startswith("read:") and s.split(":", 1)[1] in writes)}))

    def token_ausstellen(self, konto, scopes):
        self.kubectl_calls.append(("exec", konto))
        self.scopes[konto] = scopes
        self.ausgestellt += 1
        token = f"{self.ausgestellt:x}" * 40
        self.api.tokens[token] = (konto, self._forgejo_normalize_scopes(scopes))
        return token

    def ablegen(self, a, wert):
        if self.ablegen_scheitert:
            raise bootstrap.Fehler("secretsmanager put-secret-value failed")
        self.abgelegt[a["name"]] = wert

    def controller_deployed(self, ns):
        self.kubectl_calls.append(("get-deployment", ns))
        return self.deployed

    def controller_pods(self, ns):
        self.kubectl_calls.append(("get-pods", ns))
        return copy.deepcopy(self.pods)

    def controller_webhook_secret(self, ns, name):
        self.kubectl_calls.append(("get-secret", ns, name))
        if self.k8s_webhook_key is None:
            raise bootstrap.Fehler(f"secret {ns}/{name} has no data.current")
        return self.k8s_webhook_key, self.k8s_webhook_mtime

    def container_logs(self, ns, pod, container, tail=200, since_time=None):
        self.kubectl_calls.append(("logs", ns, pod, container))
        self.log_calls.append((ns, pod, container, tail, since_time))
        if since_time is not None and self.fail_log_reads > 0:
            self.fail_log_reads -= 1
            raise bootstrap.Fehler("kubectl logs failed")
        lines = list(self.logs.get((pod, container), []))
        if since_time:
            floor = bootstrap._parse_rfc3339(since_time)
            if floor is not None:
                return [ln for ln in lines if (bootstrap._parse_rfc3339(bootstrap._log_timestamp(ln)) or floor) >= floor]
        return lines[-tail:]


def lauf(name, api, umgebung, *args, capture=False):
    umgebung.api = api
    api.umgebung = umgebung
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = bootstrap.main([name, *args], umgebung=umgebung, api=api)
    combined = out.getvalue() + err.getvalue()
    for secret in ["k" * 40, "n" * 40, "b" * 40, "x" * 40, "p" * 40, "t" * 40, *umgebung.abgelegt.values()]:
        assert secret not in combined, "secret leaked to output"
    return (rc, out.getvalue(), err.getvalue()) if capture else rc


NAMES = [p.stem for p in sorted((HERE.parent / "installationen").glob("*.yaml")) if "git" in (bootstrap.installation(p.stem) or {})]


def technical_accounts(name, spec):
    """Technical Forgejo accounts expected for name/spec: (username, permission, scopes, secret_name)."""
    ns = spec["workspaces"]["controller"]["namespace"]
    accounts = [
        ("argocd-deklaration", "read", ["read:repository"], f"fabrik/{spec['factory']}/{name}/argocd/argocd-deklaration"),
        ("workspace-controller-git", "write", ["write:repository", "write:issue"], f"fabrik/{spec['factory']}/{name}/{ns}/git-token"),
    ]
    if spec.get("core") is not None:
        accounts.append(("nexus-kernel-git", "read", ["read:repository"], f"fabrik/{spec['factory']}/{name}/core/forge-token"))
    return accounts


class Schicht(unittest.TestCase):
    def test_an_installation_with_spec_git_exists(self):
        self.assertTrue(NAMES)

    def test_first_run_seeds_then_locks_and_a_second_run_writes_nothing(self):
        for name in NAMES:
            spec, api, umgebung = bootstrap.installation(name), Forgejo(), Umgebung()
            self.assertEqual(lauf(name, api, umgebung), 0)
            repo = spec["git"]["declarationRepo"]
            seed = [i for i, w in enumerate(api.writes) if w[1].endswith("/contents/tombstones.yaml")]
            team = [i for i, w in enumerate(api.writes) if w[1].endswith("/teams") and w[0] == "POST"]
            rule = [i for i, w in enumerate(api.writes) if w[1].endswith("/branch_protections")]
            self.assertEqual(len(seed), 1)
            self.assertLess(seed[0], rule[0])
            self.assertLess(team[0], rule[0])
            self.assertEqual(base64.b64decode(api.writes[seed[0]][2]["content"]), b"schema: workspaces/v1\ntombstones: []\n")
            self.assertTrue(api.da[f"/repos/{repo}"]["private"])
            self.assertLessEqual(bootstrap.MERGE.items(), api.da[f"/repos/{repo}"].items())
            self.assertTrue(api.da[f"/repos/{repo}"]["has_issues"])
            labels = {x["name"]: x for x in api.listen[f"/repos/{repo}/labels"]}
            self.assertEqual(sorted(labels), ["kind/epic", "kind/task"])
            self.assertTrue(all(x["exclusive"] for x in labels.values()))
            regel = api.da[f"/repos/{repo}/branch_protections/main"]
            self.assertTrue(regel["apply_to_admins"] and not regel["enable_push"])
            self.assertTrue(regel["enable_merge_whitelist"])
            self.assertEqual(regel["merge_whitelist_usernames"], [])
            self.assertEqual(regel["merge_whitelist_teams"], ["deklaration"])
            self.assertFalse(regel["enable_status_check"])  # no installation.yaml on main yet: the first pull request merges by review
            hooks = api.listen[f"/repos/{repo}/hooks"]
            self.assertEqual(len(hooks), 1)
            hook = hooks[0]
            namespace = spec["workspaces"]["controller"]["namespace"]
            self.assertEqual(hook["config"]["url"], f"http://workspace-controller.{namespace}.svc.cluster.local:8080/webhooks/git")
            self.assertNotIn("secret", hook["config"])  # Forgejo 15 ToHook omits secret
            self.assertEqual(api.hook_secrets[hook["id"]], "k" * 40)
            self.assertTrue(umgebung.asked[1].endswith(f"/{spec['workspaces']['controller']['webhookSecretName']}"))
            self.assertEqual(api.listen[f"/orgs/{repo.split('/')[0]}/teams"][0]["units_map"],
                             {"repo.code": "write", "repo.pulls": "write", "repo.issues": "write"})
            accounts = technical_accounts(name, spec)
            self.assertEqual(umgebung.scopes, {konto: scopes for konto, _, scopes, _ in accounts})
            if spec.get("core") is None:
                self.assertNotIn(f"fabrik/{spec['factory']}/{name}/core/forge-token", umgebung.abgelegt)
            # Repository-scoped tokens must be refused on GET /user (Forgejo 15) and accepted on GET /repos/<org>/<repo>.
            for konto, perm, _, ablage in accounts:
                self.assertIn(ablage, umgebung.abgelegt)
                self.assertEqual(api.da[f"/repos/{repo}/collaborators/{konto}/permission"], {"permission": perm})
                self.assertEqual(api.request("GET", "/user", token=umgebung.abgelegt[ablage])[0], 403)
                self.assertEqual(api.request("GET", f"/repos/{repo}", token=umgebung.abgelegt[ablage])[0], 200)
            written, issued = len(api.writes), umgebung.ausgestellt
            self.assertEqual(lauf(name, api, umgebung), 0)
            self.assertEqual(api.writes[written:], [])
            self.assertEqual(umgebung.ausgestellt, issued)

    def test_a_token_whose_scopes_differ_is_replaced_and_no_other(self):
        for name in NAMES:
            spec, api, umgebung = bootstrap.installation(name), Forgejo(), Umgebung()
            lauf(name, api, umgebung)
            ns = spec["workspaces"]["controller"]["namespace"]
            git_token = f"fabrik/{spec['factory']}/{name}/{ns}/git-token"
            before = dict(umgebung.abgelegt)
            # Tokens issued before write:issue was declared still read the repository, so only scopes tell; Forgejo
            # normalizes write:issue to drop read:issue (same as write:repository dropping read:repository).
            self.assertEqual(
                Umgebung._forgejo_normalize_scopes(["write:repository", "read:issue", "write:issue"]),
                ("write:issue", "write:repository"),
            )
            for old_scopes in (("write:repository",), ("read:issue", "write:repository")):
                alt = umgebung.abgelegt[git_token]
                api.tokens[alt] = ("workspace-controller-git", old_scopes)
                written = len(api.writes)
                rc, out, _ = lauf(name, api, umgebung, capture=True)
                self.assertEqual(rc, 0)
                self.assertIn("token of workspace-controller-git: scopes differ from write:issue,write:repository", out)
                deleted = [w[1] for w in api.writes[written:] if w[0] == "DELETE"]
                self.assertEqual(deleted, ["/admin/users/workspace-controller-git"])
                self.assertNotEqual(umgebung.abgelegt[git_token], alt)
                self.assertEqual(
                    api.tokens[umgebung.abgelegt[git_token]],
                    ("workspace-controller-git", ("write:issue", "write:repository")),
                )
                self.assertEqual({k: v for k, v in umgebung.abgelegt.items() if k != git_token},
                                 {k: v for k, v in before.items() if k != git_token})
                written = len(api.writes)
                self.assertEqual(lauf(name, api, umgebung), 0)
                self.assertEqual(api.writes[written:], [])

    def test_a_drifted_board_label_is_repaired(self):
        name = NAMES[0]
        spec, api, umgebung = bootstrap.installation(name), Forgejo(), Umgebung()
        lauf(name, api, umgebung)
        repo = spec["git"]["declarationRepo"]
        task = next(x for x in api.listen[f"/repos/{repo}/labels"] if x["name"] == "kind/task")
        task["exclusive"] = False
        api.listen[f"/repos/{repo}/labels"].append({"id": 9, "name": "bug", "color": "ee0701", "exclusive": False})
        written = len(api.writes)
        self.assertEqual(lauf(name, api, umgebung), 0)
        self.assertEqual([(w[0], w[1]) for w in api.writes[written:]], [("PATCH", f"/repos/{repo}/labels/{task['id']}")])
        self.assertTrue(task["exclusive"])

    def test_installation_yaml_on_main_adds_the_status(self):
        for name in NAMES:
            spec, api, umgebung = bootstrap.installation(name), Forgejo(), Umgebung()
            lauf(name, api, umgebung)
            repo = spec["git"]["declarationRepo"]
            api.da[f"/repos/{repo}/contents/installation.yaml"] = {"name": "installation.yaml"}
            self.assertEqual(lauf(name, api, umgebung), 0)
            regel = api.da[f"/repos/{repo}/branch_protections/main"]
            self.assertTrue(regel["enable_status_check"])
            self.assertEqual(regel["status_check_contexts"], [f"{spec['git']['statusContext']}/check"])

    def test_drift_is_repaired_with_running_controller(self):
        for name in NAMES:
            spec, api, umgebung = bootstrap.installation(name), Forgejo(), Umgebung()
            lauf(name, api, umgebung)
            repo = spec["git"]["declarationRepo"]
            # Running controller holding the matching key "k"*40 (started after Secret mtime): repair proves delivery too.
            umgebung.set_controller(in_memory_key="k" * 40, k8s_key="k" * 40, secret_mtime="2026-11-25T09:00:00Z")
            api.da[f"/repos/{repo}"].update(private=False, allow_rebase=True)
            old_hook = api.listen[f"/repos/{repo}/hooks"][0]
            old_id = old_hook["id"]
            old_hook["config"]["content_type"], old_hook["events"] = "form", ["push"]
            written = len(api.writes)
            self.assertEqual(lauf(name, api, umgebung), 0)
            new_writes = api.writes[written:]
            self.assertIn(("PATCH", f"/repos/{repo}", {"private": True, "allow_rebase": False}), new_writes)
            self.assertIn(("DELETE", f"/repos/{repo}/hooks/{old_id}", None), new_writes)
            hooks = api.listen[f"/repos/{repo}/hooks"]
            self.assertEqual(len(hooks), 1)
            self.assertNotEqual(hooks[0]["id"], old_id)
            self.assertIn(("POST", f"/repos/{repo}/hooks/{hooks[0]['id']}/tests", None), new_writes)
            self.assertEqual(hooks[0]["config"]["content_type"], "json")
            self.assertEqual(hooks[0]["events"], ["pull_request", "pull_request_review", "push"])
            self.assertEqual(api.hook_secrets[hooks[0]["id"]], "k" * 40)

    def test_a_binary_value_is_read_like_a_string(self):
        for name in NAMES:
            api = Forgejo()
            wert = base64.b64encode(json.dumps({"current": "b" * 40}).encode()).decode()
            self.assertEqual(lauf(name, api, Umgebung(antwort={"SecretBinary": wert})), 0)
            repo = bootstrap.installation(name)["git"]["declarationRepo"]
            hook = api.listen[f"/repos/{repo}/hooks"][0]
            self.assertEqual(api.hook_secrets[hook["id"]], "b" * 40)

    def test_secrets_manager_failures_fail_the_run(self):
        for name in NAMES:
            spec = bootstrap.installation(name)
            cases = [Umgebung(antwort="fehlt"), Umgebung(antwort={"SecretString": "{}"}), Umgebung(antwort={"x": 1}),
                     Umgebung(container=False), Umgebung(missing_container="/git-token")]
            if spec.get("core") is not None:
                cases.append(Umgebung(missing_container="/forge-token"))
            for umgebung in cases:
                api = Forgejo()
                self.assertEqual(lauf(name, api, umgebung), 1, umgebung.antwort)
                repo = spec["git"]["declarationRepo"]
                self.assertNotIn(f"/repos/{repo}/hooks", api.listen)

    def test_rotate_replaces_hook_before_tokens_and_proves_new_key_after_controller_restart(self):
        for name in NAMES:
            spec, api, umgebung = bootstrap.installation(name), Forgejo(), Umgebung()
            self.assertEqual(lauf(name, api, umgebung), 0)
            repo = spec["git"]["declarationRepo"]
            old_hook_id = api.listen[f"/repos/{repo}/hooks"][0]["id"]
            accounts = technical_accounts(name, spec)
            old_tokens = {ablage: umgebung.abgelegt[ablage] for _, _, _, ablage in accounts}
            # Positive-order B3.7 with 2 replicas and a sidecar: ESO synced "n"*40 and both pods restarted strictly after
            # Secret mtime; delivery lands on pod 1 while pod 0 has stale logs from earlier.
            pods = [
                _make_pod(name="workspace-controller-0", started_at="2026-11-25T09:25:00Z", containers=("spiffe-helper", "workspace-controller")),
                _make_pod(name="workspace-controller-1", started_at="2026-11-25T09:25:00Z", containers=("spiffe-helper", "workspace-controller")),
            ]
            umgebung.set_controller(in_memory_key="n" * 40, k8s_key="n" * 40, secret_mtime="2026-11-25T09:20:00Z", pods=pods)
            umgebung.delivery_pod_index = 1
            umgebung.append_log("workspace-controller-0", "workspace-controller",
                                json.dumps({"level": "INFO", "event": "webhook_authenticated", "secret_slot": "current"}),
                                ts="2026-11-25T09:26:00.999999999Z")
            # Simulate one transient kubectl logs error during the poll loop to verify retry recovery.
            umgebung.fail_log_reads = 1
            umgebung.antwort = {"SecretString": json.dumps({"current": "n" * 40})}
            written = len(api.writes)
            with mock.patch.object(bootstrap, "VERIFY_POLL", 0.0):
                rc, out, _ = lauf(name, api, umgebung, "--rotate", capture=True)
            self.assertEqual(rc, 0)
            self.assertIn("secret_slot: current", out)
            new_writes = api.writes[written:]
            for konto, perm, _, ablage in accounts:
                self.assertIn(("DELETE", f"/admin/users/{konto}", None), new_writes)
                self.assertNotEqual(umgebung.abgelegt[ablage], old_tokens[ablage])
                self.assertEqual(api.da[f"/repos/{repo}/collaborators/{konto}/permission"], {"permission": perm})
            # Must NOT PATCH the hook; must POST new hook -> test -> DELETE old hook BEFORE deleting any technical account.
            self.assertFalse(any(w[0] == "PATCH" and "/hooks/" in w[1] for w in new_writes))
            hooks = api.listen[f"/repos/{repo}/hooks"]
            self.assertEqual(len(hooks), 1)
            new_hook_id = hooks[0]["id"]
            self.assertNotEqual(new_hook_id, old_hook_id)
            self.assertEqual(api.hook_secrets[new_hook_id], "n" * 40)
            post_idx = next(i for i, w in enumerate(new_writes) if w[0] == "POST" and w[1] == f"/repos/{repo}/hooks")
            test_idx = next(i for i, w in enumerate(new_writes) if w[0] == "POST" and w[1] == f"/repos/{repo}/hooks/{new_hook_id}/tests")
            del_hook_idx = next(i for i, w in enumerate(new_writes) if w[0] == "DELETE" and w[1] == f"/repos/{repo}/hooks/{old_hook_id}")
            first_user_del = next(i for i, w in enumerate(new_writes) if w[0] == "DELETE" and w[1].startswith("/admin/users/"))
            self.assertLess(post_idx, test_idx)
            self.assertLess(test_idx, del_hook_idx)
            self.assertLess(del_hook_idx, first_user_del)
            # Only workspace-controller container is polled (never spiffe-helper sidecar), and --since-time uses whole seconds.
            self.assertTrue(umgebung.log_calls)
            self.assertEqual({call[2] for call in umgebung.log_calls}, {"workspace-controller"})
            since_args = [call[4] for call in umgebung.log_calls if call[4] is not None]
            self.assertTrue(since_args)
            for s in since_args:
                self.assertRegex(s, r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

    def test_rotate_fails_closed_before_sync_or_restart_with_two_commands(self):
        name = NAMES[0]
        spec = bootstrap.installation(name)
        repo = spec["git"]["declarationRepo"]
        ns = spec["workspaces"]["controller"]["namespace"]
        sec = spec["workspaces"]["controller"]["webhookSecretName"]
        accounts = technical_accounts(name, spec)

        # Case A: Controller Secret still holds the old key "k"*40 (ESO not synced yet) OR pod started at/before
        # secret_mtime -> MUST fail closed BEFORE writing anything, printing BOTH exact commands (force-sync + restart).
        fail_cases = [
            ("old-key-before-sync", "k" * 40, "k" * 40, "2026-11-25T09:00:00Z", "2026-11-25T09:05:00Z"),
            ("synced-pod-before-mtime", "k" * 40, "n" * 40, "2026-11-25T09:20:00Z", "2026-11-25T09:05:00Z"),
            ("synced-pod-equal-mtime", "k" * 40, "n" * 40, "2026-11-25T09:20:00Z", "2026-11-25T09:20:00Z"),
        ]
        for label, mem_key, k8s_key, mtime, started in fail_cases:
            api, umgebung = Forgejo(), Umgebung()
            self.assertEqual(lauf(name, api, umgebung), 0, label)
            old_id = api.listen[f"/repos/{repo}/hooks"][0]["id"]
            old_tokens = {ablage: umgebung.abgelegt[ablage] for _, _, _, ablage in accounts}
            umgebung.set_controller(
                in_memory_key=mem_key,
                k8s_key=k8s_key,
                secret_mtime=mtime,
                pods=[_make_pod(started_at=started)],
            )
            umgebung.antwort = {"SecretString": json.dumps({"current": "n" * 40})}
            written = len(api.writes)
            rc, _, err = lauf(name, api, umgebung, "--rotate", capture=True)
            self.assertEqual(rc, 1, label)
            self.assertEqual(api.writes[written:], [], label)
            self.assertEqual([h["id"] for h in api.listen[f"/repos/{repo}/hooks"]], [old_id], label)
            self.assertEqual({a: umgebung.abgelegt[a] for a in old_tokens}, old_tokens, label)
            self.assertIn(f"kubectl --context {name} -n {ns} annotate externalsecret {sec} external-secrets.io/force-sync=", err, label)
            self.assertIn(f"kubectl --context {name} -n {ns} rollout restart deploy/workspace-controller", err, label)
            self.assertIn(f"kubectl --context {name} -n {ns} rollout status deploy/workspace-controller", err, label)

        # Case B: Secret synced to "n"*40 and controller restarted strictly after secret_mtime -> succeeds positively.
        api, umgebung = Forgejo(), Umgebung()
        self.assertEqual(lauf(name, api, umgebung), 0)
        umgebung.set_controller(
            in_memory_key="n" * 40,
            k8s_key="n" * 40,
            secret_mtime="2026-11-25T09:20:00Z",
            pods=[_make_pod(started_at="2026-11-25T09:25:00Z")],
        )
        umgebung.antwort = {"SecretString": json.dumps({"current": "n" * 40})}
        self.assertEqual(lauf(name, api, umgebung, "--rotate"), 0)
        self.assertEqual(len(api.listen[f"/repos/{repo}/hooks"]), 1)

    def test_planted_faults_fail_closed_roll_back_and_leave_accounts_untouched(self):
        name = NAMES[0]
        spec = bootstrap.installation(name)
        repo = spec["git"]["declarationRepo"]
        accounts = technical_accounts(name, spec)

        def setup_post_restart():
            api, umgebung = Forgejo(), Umgebung()
            self.assertEqual(lauf(name, api, umgebung), 0)
            old_id = api.listen[f"/repos/{repo}/hooks"][0]["id"]
            old_tokens = {ablage: umgebung.abgelegt[ablage] for _, _, _, ablage in accounts}
            umgebung.set_controller(
                in_memory_key="n" * 40,
                k8s_key="n" * 40,
                secret_mtime="2026-11-25T09:20:00Z",
                pods=[_make_pod(started_at="2026-11-25T09:25:00Z")],
            )
            umgebung.antwort = {"SecretString": json.dumps({"current": "n" * 40})}
            return api, umgebung, old_id, old_tokens

        # 1. Planted fault: mock Forgejo stores a DIFFERENT (third) key "t"*40 than the one sent in POST /hooks ("n"*40).
        # Under the positive order, the controller rejects the third key -> MUST FAIL proof, roll back new hook, keep old hook & accounts!
        api, umgebung, old_id, old_tokens = setup_post_restart()
        api.force_hook_secret = "t" * 40
        written = len(api.writes)
        rc, _, err = lauf(name, api, umgebung, "--rotate", capture=True)
        self.assertEqual(rc, 1)
        self.assertIn("expected authenticated (secret_slot: current), observed rejected", err)
        self.assertEqual([h["id"] for h in api.listen[f"/repos/{repo}/hooks"]], [old_id])
        self.assertEqual(api.hook_secrets[old_id], "k" * 40)
        self.assertEqual([w for w in api.writes[written:] if w[1].startswith("/admin/users")], [])
        self.assertEqual({a: umgebung.abgelegt[a] for a in old_tokens}, old_tokens)

        # 2. Planted fault: Forgejo ignores new secret and keeps signing with OLD key "k"*40.
        api, umgebung, old_id, old_tokens = setup_post_restart()
        api.force_hook_secret = "k" * 40
        written = len(api.writes)
        self.assertEqual(lauf(name, api, umgebung, "--rotate"), 1)
        self.assertEqual([h["id"] for h in api.listen[f"/repos/{repo}/hooks"]], [old_id])
        self.assertEqual([w for w in api.writes[written:] if w[1].startswith("/admin/users")], [])
        self.assertEqual({a: umgebung.abgelegt[a] for a in old_tokens}, old_tokens)

        # 3. Forgejo drops secret (empty -> webhook-signature-missing) or controller reports any rejection error code.
        for fault_name, hook_secret, err_code in [
            ("empty-secret", "", None),
            ("malformed-code", "n" * 40, "webhook-signature-malformed"),
            ("unavailable-code", "n" * 40, "webhook-secret-unavailable"),
            ("unknown-code", "n" * 40, "something-else"),
        ]:
            api, umgebung, old_id, _ = setup_post_restart()
            api.force_hook_secret = hook_secret
            umgebung.force_error_code = err_code
            self.assertEqual(lauf(name, api, umgebung, "--rotate"), 1, fault_name)
            self.assertEqual([h["id"] for h in api.listen[f"/repos/{repo}/hooks"]], [old_id], fault_name)

        # 4. Controller emits webhook_authenticated on any slot other than "current" (or missing secret_slot) -> mismatch!
        for fault_name, slot in [
            ("previous-slot", "previous"),
            ("other-slot", "staging"),
            ("missing-slot", "<missing>"),
        ]:
            api, umgebung, old_id, _ = setup_post_restart()
            umgebung.force_secret_slot = slot
            self.assertEqual(lauf(name, api, umgebung, "--rotate"), 1, fault_name)
            self.assertEqual([h["id"] for h in api.listen[f"/repos/{repo}/hooks"]], [old_id], fault_name)

        # 5. Non-204 from POST .../tests rolls back new hook and exits 1.
        api, umgebung, old_id, _ = setup_post_restart()
        api.test_status = 500
        self.assertEqual(lauf(name, api, umgebung, "--rotate"), 1)
        self.assertEqual([h["id"] for h in api.listen[f"/repos/{repo}/hooks"]], [old_id])

        # 6. Test delivery never reaches controller (timeout) rolls back new hook and exits 1.
        api, umgebung, old_id, _ = setup_post_restart()
        api.drop_test_deliveries = True
        with mock.patch.object(bootstrap, "VERIFY_TIMEOUT", 0.0), mock.patch.object(bootstrap, "VERIFY_POLL", 0.0):
            self.assertEqual(lauf(name, api, umgebung, "--rotate"), 1)
        self.assertEqual([h["id"] for h in api.listen[f"/repos/{repo}/hooks"]], [old_id])

        # 7. Rollback DELETE failure logs a warning on stderr and still exits 1.
        api, umgebung, old_id, _ = setup_post_restart()
        api.test_status = 500
        api.delete_hook_status = 500
        rc, _, err = lauf(name, api, umgebung, "--rotate", capture=True)
        self.assertEqual(rc, 1)
        self.assertIn("warning: rollback DELETE", err)

        # 8. POST /repos/{repo}/hooks refused for duplicate URL (e.g. 422) surfaces duplicate URL cause without touching old hook or accounts.
        api, umgebung, old_id, old_tokens = setup_post_restart()
        api.reject_duplicate_hook_status = 422
        api.reject_duplicate_hook_message = "webhook url already exists"
        written = len(api.writes)
        rc, _, err = lauf(name, api, umgebung, "--rotate", capture=True)
        self.assertEqual(rc, 1)
        self.assertIn("duplicate webhook URL", err)
        self.assertEqual([h["id"] for h in api.listen[f"/repos/{repo}/hooks"]], [old_id])
        self.assertEqual([w for w in api.writes[written:] if w[1].startswith("/admin/users")], [])
        self.assertEqual({a: umgebung.abgelegt[a] for a in old_tokens}, old_tokens)

    def test_rotate_preflight_refuses_unready_scaled_zero_or_straddling_controller(self):
        name = NAMES[0]
        cases = [
            ("not-ready", [_make_pod(ready=False)], "k" * 40, "2026-11-25T09:00:00Z"),
            ("terminating", [_make_pod(deleting=True)], "k" * 40, "2026-11-25T09:00:00Z"),
            ("deployed-zero-pods", [], "k" * 40, "2026-11-25T09:00:00Z"),
            ("deployed-only-failed-pod", [_make_pod(phase="Failed", ready=False)], "k" * 40, "2026-11-25T09:00:00Z"),
            ("straddling-rollout", [
                _make_pod(name="workspace-controller-old", started_at="2026-11-25T09:05:00Z"),
                _make_pod(name="workspace-controller-new", started_at="2026-11-25T09:25:00Z"),
            ], "k" * 40, "2026-11-25T09:20:00Z"),
        ]
        for label, pods, k8s_key, mtime in cases:
            api, umgebung = Forgejo(), Umgebung()
            self.assertEqual(lauf(name, api, umgebung), 0, label)
            umgebung.set_controller(in_memory_key=k8s_key, k8s_key=k8s_key,
                                    secret_mtime=mtime, pods=pods, deployed=True)
            written = len(api.writes)
            self.assertEqual(lauf(name, api, umgebung, "--rotate"), 1, label)
            self.assertEqual(api.writes[written:], [], label)

    def test_plain_run_with_one_matching_hook_and_down_controller_makes_no_writes_or_kubectl_calls(self):
        name = NAMES[0]
        cases = [
            ("scaled-zero", [], "k" * 40),
            ("unready-pod", [_make_pod(ready=False)], "k" * 40),
            ("failed-pod", [_make_pod(phase="Failed", ready=False)], "k" * 40),
            ("old-secret", [_make_pod(started_at="2026-11-25T09:05:00Z")], "x" * 40),
        ]
        for label, pods, k8s_key in cases:
            api, umgebung = Forgejo(), Umgebung()
            self.assertEqual(lauf(name, api, umgebung), 0, label)
            umgebung.set_controller(in_memory_key=k8s_key, k8s_key=k8s_key, pods=pods, deployed=True)
            umgebung.kubectl_calls.clear()
            written = len(api.writes)
            self.assertEqual(lauf(name, api, umgebung), 0, label)
            self.assertEqual(api.writes[written:], [], label)
            self.assertEqual(umgebung.kubectl_calls, [], label)

    def test_plain_run_with_no_existing_hook_and_unready_controller_creates_hook_without_proof(self):
        name = NAMES[0]
        spec = bootstrap.installation(name)
        repo = spec["git"]["declarationRepo"]
        cases = [
            ("unready-pod", [_make_pod(ready=False)], "k" * 40),
            ("scaled-zero", [], "k" * 40),
            ("old-secret", [_make_pod(started_at="2026-11-25T09:05:00Z")], "x" * 40),
        ]
        for label, pods, k8s_key in cases:
            api, umgebung = Forgejo(), Umgebung()
            self.assertEqual(lauf(name, api, umgebung), 0, label)
            # Remove all hooks so 0 hooks match URL while controller is deployed and not ready/synced.
            api.listen[f"/repos/{repo}/hooks"] = []
            api.hook_secrets.clear()
            umgebung.set_controller(in_memory_key=k8s_key, k8s_key=k8s_key, pods=pods, deployed=True)
            umgebung.kubectl_calls.clear()
            written = len(api.writes)
            self.assertEqual(lauf(name, api, umgebung), 0, label)
            hooks = api.listen[f"/repos/{repo}/hooks"]
            self.assertEqual(len(hooks), 1, label)
            self.assertEqual(api.hook_secrets[hooks[0]["id"]], "k" * 40, label)
            new_writes = api.writes[written:]
            self.assertFalse(any(w[1].endswith("/tests") for w in new_writes), label)
            self.assertEqual(umgebung.kubectl_calls, [], label)

    def test_plain_rerun_recovers_duplicate_hooks_after_crash_before_delete_with_controller(self):
        name = NAMES[0]
        spec, api, umgebung = bootstrap.installation(name), Forgejo(), Umgebung()
        self.assertEqual(lauf(name, api, umgebung), 0)
        repo = spec["git"]["declarationRepo"]
        old_id = api.listen[f"/repos/{repo}/hooks"][0]["id"]
        umgebung.set_controller(
            in_memory_key="n" * 40,
            k8s_key="n" * 40,
            secret_mtime="2026-11-25T09:20:00Z",
            pods=[_make_pod(started_at="2026-11-25T09:25:00Z")],
        )
        umgebung.antwort = {"SecretString": json.dumps({"current": "n" * 40})}
        api.fehlt_bei = ("DELETE", f"/repos/{repo}/hooks/{old_id}")
        with self.assertRaises(SystemExit):
            lauf(name, api, umgebung, "--rotate")
        api.fehlt_bei = None
        # Both old and new hooks remain after crash before DELETE.
        self.assertEqual(len(api.listen[f"/repos/{repo}/hooks"]), 2)
        # Plain rerun (without --rotate) detects duplicate hooks, proves replacement against running controller, and removes both stale hooks.
        self.assertEqual(lauf(name, api, umgebung), 0)
        hooks = api.listen[f"/repos/{repo}/hooks"]
        self.assertEqual(len(hooks), 1)
        self.assertEqual(api.hook_secrets[hooks[0]["id"]], "n" * 40)

    def test_rotate_refuses_a_technical_account_that_is_an_admin(self):
        for name in NAMES:
            spec = bootstrap.installation(name)
            for konto, _, _, _ in technical_accounts(name, spec):
                api, umgebung = Forgejo(), Umgebung()
                lauf(name, api, umgebung)
                api.da[f"/users/{konto}"]["is_admin"] = True
                written = len(api.writes)
                self.assertEqual(lauf(name, api, umgebung, "--rotate"), 1, konto)
                self.assertEqual([w for w in api.writes[written:] if w[0] == "DELETE"], [], konto)

    def test_rotate_checks_everything_before_it_deletes(self):
        for name in NAMES:
            spec = bootstrap.installation(name)
            accounts = technical_accounts(name, spec)
            for falle in ("orgs", "repos", "schluessel"):
                api, umgebung = Forgejo(), Umgebung()
                lauf(name, api, umgebung)
                if falle == "schluessel":
                    umgebung.antwort = {"SecretString": "{}"}
                else:
                    api.listen[f"/users/workspace-controller-git/{falle}"] = [{"id": 1}]
                written = len(api.writes)
                self.assertEqual(lauf(name, api, umgebung, "--rotate"), 1, falle)
                self.assertEqual(api.writes[written:], [], falle)
                for konto, _, _, ablage in accounts:
                    self.assertEqual(api.tokens.get(umgebung.abgelegt[ablage])[0], konto)

    def test_a_plain_rerun_after_a_crash_in_the_rotation_issues_a_working_token(self):
        for name in NAMES:
            spec = bootstrap.installation(name)
            accounts = technical_accounts(name, spec)
            for crash in ("nach dem Loeschen", "vor dem Ablegen"):
                api, umgebung = Forgejo(), Umgebung()
                lauf(name, api, umgebung)
                if crash == "nach dem Loeschen":
                    api.fehlt_bei = ("POST", "/admin/users")
                    with self.assertRaises(SystemExit):
                        lauf(name, api, umgebung, "--rotate")
                    api.fehlt_bei = None
                else:
                    umgebung.ablegen_scheitert = True
                    self.assertEqual(lauf(name, api, umgebung, "--rotate"), 1)
                    umgebung.ablegen_scheitert = False
                orphaned = set(api.tokens)
                for _, _, _, ablage in accounts:
                    self.assertNotIn(umgebung.abgelegt[ablage], api.tokens, crash)  # the stored tokens died with their accounts
                self.assertEqual(lauf(name, api, umgebung), 0, crash)
                for konto, _, _, ablage in accounts:
                    self.assertEqual(api.tokens.get(umgebung.abgelegt[ablage])[0], konto, crash)
                    # Recovery must not leave orphaned tokens behind from a failed put-secret-value.
                    self.assertEqual([t for t, (u, _) in api.tokens.items() if u == konto], [umgebung.abgelegt[ablage]], crash)
                self.assertFalse(orphaned & set(api.tokens), crash)

    def test_reissue_on_existing_account_revokes_stale_tokens(self):
        for name in NAMES:
            spec = bootstrap.installation(name)
            for konto, _, _, ablage in technical_accounts(name, spec):
                api, umgebung = Forgejo(), Umgebung()
                self.assertEqual(lauf(name, api, umgebung), 0)
                old_token = umgebung.abgelegt[ablage]
                umgebung.abgelegt[ablage] = "0" * 40  # stored secret is dead while old_token still lives in Forgejo
                self.assertEqual(lauf(name, api, umgebung), 0)
                new_token = umgebung.abgelegt[ablage]
                self.assertNotEqual(new_token, old_token)
                self.assertNotIn(old_token, api.tokens)
                self.assertEqual([t for t, (u, _) in api.tokens.items() if u == konto], [new_token])
                written, issued = len(api.writes), umgebung.ausgestellt
                self.assertEqual(lauf(name, api, umgebung), 0)
                self.assertEqual(api.writes[written:], [])
                self.assertEqual(umgebung.ausgestellt, issued)

    def test_probe_user_with_forgejo_group_is_created_and_added_to_deklaration(self):
        for name in NAMES:
            spec = copy.deepcopy(bootstrap.installation(name))
            spec["lebensdauer"] = "2027-01-01"
            stream_group = f"/{spec['factory']}/{spec['identity']['streams'][0]}/admin"
            spec["identity"]["probeUser"] = {"name": "probe-bot", "groups": ["/forgejo", stream_group]}
            api, umgebung = Forgejo(), Umgebung()
            with mock.patch.object(bootstrap, "installation", return_value=spec):
                # Dry-run writes nothing and plans probe-bot creation + team membership.
                self.assertEqual(lauf(name, api, umgebung, "--dry-run"), 0)
                self.assertEqual(api.writes, [])
                # Real run creates non-admin probe-bot and adds it to team deklaration (id 7).
                self.assertEqual(lauf(name, api, umgebung), 0)
                self.assertIn("/users/probe-bot", api.da)
                self.assertIn("/teams/7/members/probe-bot", api.da)
                # Second run writes nothing and issues zero new tokens.
                written, issued = len(api.writes), umgebung.ausgestellt
                self.assertEqual(lauf(name, api, umgebung), 0)
                self.assertEqual(api.writes[written:], [])
                self.assertEqual(umgebung.ausgestellt, issued)
                # --rotate rotates technical accounts only; probe-bot is preserved.
                written = len(api.writes)
                self.assertEqual(lauf(name, api, umgebung, "--rotate"), 0)
                self.assertNotIn(("DELETE", "/admin/users/probe-bot", None), api.writes[written:])
                self.assertIn("/users/probe-bot", api.da)
                # An admin probe-bot is refused.
                api.da["/users/probe-bot"]["is_admin"] = True
                self.assertEqual(lauf(name, api, umgebung), 1)
            # probeUser colliding with the Forgejo organisation name is refused (exit 2).
            org = spec["git"]["declarationRepo"].split("/", 1)[0]
            bad_spec = copy.deepcopy(spec)
            bad_spec["identity"]["probeUser"] = {"name": org, "groups": ["/forgejo"]}
            with mock.patch.object(bootstrap, "installation", return_value=bad_spec):
                self.assertEqual(lauf(name, Forgejo(), Umgebung()), 2)

    def test_probe_user_skipped_for_permanent_installation_or_without_forgejo_group(self):
        for name in NAMES:
            base = copy.deepcopy(bootstrap.installation(name))
            stream_group = f"/{base['factory']}/{base['identity']['streams'][0]}/admin"
            cases = [
                ("dauerhaft", {"name": "probe-bot", "groups": ["/forgejo"]}),
                ("2027-01-01", {"name": "probe-bot", "groups": [stream_group]}),
            ]
            for lebensdauer, probe_user in cases:
                spec = copy.deepcopy(base)
                spec["lebensdauer"] = lebensdauer
                spec["identity"]["probeUser"] = probe_user
                api, umgebung = Forgejo(), Umgebung()
                with mock.patch.object(bootstrap, "installation", return_value=spec):
                    self.assertEqual(lauf(name, api, umgebung), 0)
                    self.assertNotIn("/users/probe-bot", api.da)
                    self.assertNotIn("/teams/7/members/probe-bot", api.da)

    def test_dry_run_of_a_rotation_plans_the_account_and_hook_replacement(self):
        for name in NAMES:
            spec, api, umgebung = bootstrap.installation(name), Forgejo(), Umgebung()
            lauf(name, api, umgebung)
            repo = spec["git"]["declarationRepo"]
            hook_id = api.listen[f"/repos/{repo}/hooks"][0]["id"]
            written = len(api.writes)
            rc, out, _ = lauf(name, api, umgebung, "--dry-run", "--rotate", capture=True)
            self.assertEqual(rc, 0)
            self.assertEqual(api.writes[written:], [])
            for konto, _, _, _ in technical_accounts(name, spec):
                self.assertIn(f"plan: DELETE /admin/users/{konto}", out)
            if spec.get("core") is None:
                self.assertNotIn("plan: DELETE /admin/users/nexus-kernel-git", out)
            self.assertIn("plan: POST /admin/users", out)
            self.assertIn(f"plan: POST /repos/{repo}/hooks", out)
            self.assertIn(f"plan: POST /repos/{repo}/hooks/<new>/tests", out)
            self.assertIn(f"plan: DELETE /repos/{repo}/hooks/{hook_id}", out)

    def test_dry_run_writes_nothing(self):
        for name in NAMES:
            api = Forgejo()
            self.assertEqual(lauf(name, api, Umgebung(), "--dry-run"), 0)
            self.assertEqual(api.writes, [])

    def test_forgejo_null_empty_lists_in_branch_protection_are_idempotent(self):
        for name in NAMES:
            api, umgebung = Forgejo(null_empty_lists=True), Umgebung()
            self.assertEqual(lauf(name, api, umgebung), 0)
            written, issued = len(api.writes), umgebung.ausgestellt
            self.assertEqual(lauf(name, api, umgebung), 0)
            self.assertEqual(api.writes[written:], [])
            self.assertEqual(umgebung.ausgestellt, issued)

    def test_core_adds_read_only_kernel_account_and_standalone_omits_it(self):
        standalone = next(n for n in NAMES if bootstrap.installation(n).get("core") is None)
        base = copy.deepcopy(bootstrap.installation(standalone))
        self.assertNotIn("core", base)
        # Standalone omits nexus-kernel-git completely.
        api_std, umg_std = Forgejo(), Umgebung()
        self.assertEqual(lauf(standalone, api_std, umg_std), 0)
        self.assertNotIn("/users/nexus-kernel-git", api_std.da)

        # With spec.core declared, bootstrap creates read-only nexus-kernel-git -> core/forge-token, verifies idempotence and rotation.
        spec = copy.deepcopy(base)
        spec["core"] = {"kernelAudience": "nexus-kernel"}
        repo = spec["git"]["declarationRepo"]
        ablage_kern = f"fabrik/{spec['factory']}/{standalone}/core/forge-token"
        api, umg = Forgejo(), Umgebung()
        with mock.patch.object(bootstrap, "installation", return_value=spec):
            self.assertEqual(lauf(standalone, api, umg), 0)
            self.assertIn(ablage_kern, umg.abgelegt)
            self.assertEqual(umg.scopes["nexus-kernel-git"], ["read:repository"])
            self.assertEqual(api.da[f"/repos/{repo}/collaborators/nexus-kernel-git/permission"], {"permission": "read"})
            self.assertEqual(api.request("GET", f"/repos/{repo}", token=umg.abgelegt[ablage_kern])[0], 200)
            written, issued = len(api.writes), umg.ausgestellt
            self.assertEqual(lauf(standalone, api, umg), 0)
            self.assertEqual(api.writes[written:], [])
            self.assertEqual(umg.ausgestellt, issued)
            old_kern = umg.abgelegt[ablage_kern]
            self.assertEqual(lauf(standalone, api, umg, "--rotate"), 0)
            self.assertNotEqual(umg.abgelegt[ablage_kern], old_kern)
            self.assertIn(("DELETE", "/admin/users/nexus-kernel-git", None), api.writes[written:])
            # probeUser colliding with nexus-kernel-git is refused (exit 2).
            bad = copy.deepcopy(spec)
            bad["lebensdauer"] = "2027-01-01"
            bad["identity"]["probeUser"] = {"name": "nexus-kernel-git", "groups": ["/forgejo"]}
        with mock.patch.object(bootstrap, "installation", return_value=bad):
            self.assertEqual(lauf(standalone, Forgejo(), Umgebung()), 2)

    def test_helpers_log_parsing_anchor_events_and_kube_errors(self):
        # Flattened workspace-controller JSON (real format: event, secret_slot, error_code).
        self.assertEqual(
            bootstrap._parse_webhook_event('2026-11-25T09:30:01.123456789Z {"level":"INFO","event":"webhook_authenticated","secret_slot":"current"}'),
            "authenticated",
        )
        self.assertEqual(
            bootstrap._parse_webhook_event('2026-11-25T09:30:01.123456789Z {"level":"INFO","event":"webhook_authenticated","secret_slot":"previous"}'),
            "authenticated-previous",
        )
        self.assertEqual(
            bootstrap._parse_webhook_event('2026-11-25T09:30:01.123456789Z {"level":"INFO","event":"webhook_authenticated"}'),
            "authenticated-unknown",
        )
        self.assertEqual(
            bootstrap._parse_webhook_event('2026-11-25T09:30:01.123456789Z INFO webhook_authenticated secret_slot=current'),
            "authenticated",
        )
        self.assertEqual(
            bootstrap._parse_webhook_event('2026-11-25T09:30:01.123456789Z INFO webhook_authenticated secret_slot=other'),
            "authenticated-other",
        )
        self.assertEqual(
            bootstrap._parse_webhook_event('2026-11-25T09:30:01.123456789Z INFO webhook_authenticated'),
            "authenticated-unknown",
        )
        self.assertEqual(
            bootstrap._parse_webhook_event('2026-11-25T09:30:01.123456789Z {"level":"WARN","event":"webhook_hmac_rejected","error_code":"webhook-signature-invalid"}'),
            "rejected",
        )
        self.assertEqual(
            bootstrap._parse_webhook_event('2026-11-25T09:30:01.123456789Z {"level":"WARN","event":"webhook_hmac_rejected","error_code":"webhook-signature-missing"}'),
            "rejected-missing",
        )
        self.assertEqual(
            bootstrap._parse_webhook_event('2026-11-25T09:30:01.123456789Z {"level":"WARN","event":"webhook_hmac_rejected","error_code":"webhook-signature-malformed"}'),
            "rejected-malformed",
        )
        self.assertEqual(
            bootstrap._parse_webhook_event('2026-11-25T09:30:01.123456789Z {"level":"WARN","event":"webhook_hmac_rejected","error_code":"webhook-secret-unavailable"}'),
            "rejected-unavailable",
        )
        self.assertEqual(
            bootstrap._parse_webhook_event('2026-11-25T09:30:01.123456789Z {"level":"WARN","event":"webhook_hmac_rejected"}'),
            "rejected-other",
        )
        self.assertEqual(
            bootstrap._parse_webhook_event('2026-11-25T09:30:01.123456789Z WARN webhook_hmac_rejected webhook-signature-invalid'),
            "rejected",
        )
        self.assertEqual(
            bootstrap._parse_webhook_event('2026-11-25T09:30:01.123456789Z WARN webhook_hmac_rejected'),
            "rejected-other",
        )
        self.assertIsNone(bootstrap._parse_webhook_event('2026-11-25T09:30:01.123456789Z {"event":"reconcile_done"}'))

        # _new_log_lines: empty before, duplicate lines, scrolled-out timestamped anchor, and fail-closed untimestamped loss.
        self.assertEqual(bootstrap._new_log_lines([], ["a", "b"]), ["a", "b"])
        self.assertEqual(bootstrap._new_log_lines(["dup", "mid", "dup"], ["dup", "mid", "dup", "new1", "dup"]), ["new1", "dup"])
        self.assertEqual(
            bootstrap._new_log_lines(["2026-11-25T09:30:01.500000000Z old"], [
                "2026-11-25T09:30:01.400000000Z older",
                "2026-11-25T09:30:01.600000000Z newer",
            ]),
            ["2026-11-25T09:30:01.600000000Z newer"],
        )
        with self.assertRaises(bootstrap.Fehler):
            bootstrap._new_log_lines(["no-ts-old"], ["completely-different"])

        # _hook_passt: pull_request_review_approved alone must NOT satisfy pull_request.
        spec = bootstrap.installation(NAMES[0])
        b = bootstrap.Bootstrap(bootstrap.schicht_eingabe(NAMES[0], spec), Forgejo(), Umgebung(), dry=False)
        want = {"type": "forgejo", "active": True, "branch_filter": "*"}
        events = ["pull_request", "pull_request_review", "push"]
        cfg = {"url": b.e["webhook"], "content_type": "json"}
        self.assertFalse(b._hook_passt(dict(want, config=cfg, events=["pull_request_review_approved", "push"]), want, events))
        self.assertTrue(b._hook_passt(dict(want, config=cfg, events=["pull_request_only", "pull_request_review_approved", "push"]), want, events))

        # _kubectl_verb and Kube.kubectl error/timeout formatting.
        self.assertEqual(bootstrap._kubectl_verb(("-n", "ws-ctrl", "get", "pods")), "get")
        kube = bootstrap.Kube(NAMES[0])
        with mock.patch.object(subprocess, "run", return_value=types.SimpleNamespace(returncode=1, stdout="", stderr="err")):
            with self.assertRaisesRegex(bootstrap.Fehler, r"^kubectl logs failed$"):
                kube.kubectl("-n", "ws-ctrl", "logs", "pod-0")
        with mock.patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired(cmd="kubectl", timeout=30)):
            with self.assertRaisesRegex(bootstrap.Fehler, r"^kubectl get timed out$"):
                kube.kubectl("-n", "ws-ctrl", "get", "pods")

        # _secret_data_mtime ignores separate-manager metadata entries without f:data, and controller_webhook_secret ignores any data.previous.
        sec = {
            "metadata": {
                "creationTimestamp": "2026-11-25T08:00:00Z",
                "managedFields": [
                    {"manager": "external-secrets", "time": "2026-11-25T09:00:00Z", "fieldsV1": {"f:data": {"f:current": {}}}},
                    {"manager": "kubectl-annotate", "time": "2026-11-25T10:00:00Z", "fieldsV1": {"f:metadata": {"f:annotations": {}}}},
                ],
            },
            "data": {
                "current": base64.b64encode(b"c" * 40).decode(),
                "previous": "not-even-valid-base64!!!",
            },
        }
        self.assertEqual(bootstrap._secret_data_mtime(sec), bootstrap._parse_rfc3339("2026-11-25T09:00:00Z"))
        with mock.patch.object(subprocess, "run", return_value=types.SimpleNamespace(returncode=0, stdout=json.dumps(sec), stderr="")):
            self.assertEqual(
                kube.controller_webhook_secret("ws-ctrl", "webhook-secret"),
                ("c" * 40, bootstrap._parse_rfc3339("2026-11-25T09:00:00Z")),
            )


if __name__ == "__main__":
    unittest.main()
