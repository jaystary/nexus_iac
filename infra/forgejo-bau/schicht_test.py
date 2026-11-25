#!/usr/bin/env python3
"""The layer's part of bootstrap.py against a Forgejo that only remembers: the seed before the rule of main, the status
required once main holds installation.yaml, the team of /forgejo, Argo CD's reading account with its token in Secrets
Manager, the webhook signed with the key of Secrets Manager, repairs of drift, failures of Secrets Manager, a second run
that writes nothing, and a rotation. Standard library only."""
import base64
import importlib.util
import io
import json
import pathlib
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout

HERE = pathlib.Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("bootstrap", HERE / "bootstrap.py")
bootstrap = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bootstrap)


class Forgejo:
    def __init__(self):
        self.da, self.writes, self.listen, self.tokens, self.fehlt_bei = {}, [], {}, {}, None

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
        if method == "GET":
            if path in self.listen:
                return 200, self.listen[path]
            return (200, self.da[path]) if path in self.da else (404, None)
        self.writes.append((method, path, body))
        teile = path.split("/")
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
            self.da[f"{path}/{body['rule_name']}"] = body
        elif "/branch_protections/" in path:
            self.da[path] = body
        elif path.endswith("/hooks"):
            self.listen.setdefault(path, []).append(dict(body, id=len(self.listen.get(path, [])) + 1))
        elif "/hooks/" in path:
            hooks = self.listen["/".join(teile[:-1])]
            next(h for h in hooks if h["id"] == int(teile[-1])).update(body)
        elif path.endswith("/teams") and teile[1] == "orgs":
            self.listen.setdefault(path, []).append(dict(body, id=7))
        elif teile[1] == "repos" and teile[4] == "teams":
            self.listen.setdefault("/teams/7/repos", []).append({"full_name": f"{teile[2]}/{teile[3]}"})
        elif method == "DELETE" and path.startswith("/admin/users/"):
            self.da = {k: v for k, v in self.da.items() if k != f"/users/{teile[3]}" and f"/collaborators/{teile[3]}/" not in k}
            self.tokens = {t: info for t, info in self.tokens.items() if info[0] != teile[3]}
        elif path == "/admin/users":
            self.da[f"/users/{body['username']}"] = {"login": body["username"], "id": len(self.writes) + 10}
        elif "/collaborators/" in path:
            self.da[f"{path}/permission"] = {"permission": body["permission"]}
        return 201, None


class Umgebung:
    def __init__(self, antwort=None, container=True):
        self.antwort = antwort if antwort is not None else {"SecretString": json.dumps({"current": "k" * 40})}
        self.container, self.abgelegt, self.asked, self.api, self.ablegen_scheitert = container, {}, None, None, False

    def sm(self, verb, name, eingabe=None):
        self.asked = (verb, name)
        if self.antwort == "fehlt":
            return types.SimpleNamespace(returncode=254, stdout="", stderr="ResourceNotFoundException")
        return types.SimpleNamespace(returncode=0, stdout=json.dumps(self.antwort), stderr="")

    def ablage_bereit(self, a):
        return self.container

    def ablage_da(self, a):
        return a["name"] in self.abgelegt

    def wert(self, a):
        return self.abgelegt.get(a["name"])

    def token_ausstellen(self, konto, scopes):
        self.scopes = scopes
        self.ausgestellt = getattr(self, "ausgestellt", 0) + 1
        token = f"{self.ausgestellt:x}" * 40
        self.api.tokens[token] = (konto, tuple(scopes))
        return token

    def ablegen(self, a, wert):
        if self.ablegen_scheitert:
            raise bootstrap.Fehler("secretsmanager put-secret-value failed")
        self.abgelegt[a["name"]] = wert


def lauf(name, api, umgebung, *args):
    umgebung.api = api
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        return bootstrap.main([name, *args], umgebung=umgebung, api=api)


NAMES = [p.stem for p in sorted((HERE.parent / "installationen").glob("*.yaml")) if "git" in (bootstrap.installation(p.stem) or {})]


class Schicht(unittest.TestCase):
    def test_an_installation_with_spec_git_exists(self):
        self.assertTrue(NAMES)

    def test_first_run_seeds_then_locks_and_a_second_run_writes_nothing(self):
        for name in NAMES:
            spec, api, umgebung = bootstrap.installation(name), Forgejo(), Umgebung()
            self.assertEqual(lauf(name, api, umgebung), 0)
            repo = spec["git"]["declarationRepo"]
            seed = [i for i, w in enumerate(api.writes) if w[1].endswith("/contents/tombstones.yaml")]
            rule = [i for i, w in enumerate(api.writes) if w[1].endswith("/branch_protections")]
            self.assertEqual(len(seed), 1)
            self.assertLess(seed[0], rule[0])
            self.assertEqual(base64.b64decode(api.writes[seed[0]][2]["content"]), b"schema: workspaces/v1\ntombstones: []\n")
            self.assertTrue(api.da[f"/repos/{repo}"]["private"])
            regel = api.da[f"/repos/{repo}/branch_protections/main"]
            self.assertTrue(regel["apply_to_admins"] and not regel["enable_push"])
            self.assertFalse(regel["enable_status_check"])  # no installation.yaml on main yet: the first pull request merges by review
            hook = api.listen[f"/repos/{repo}/hooks"][0]
            namespace = spec["workspaces"]["controller"]["namespace"]
            self.assertEqual(hook["config"]["url"], f"http://workspace-controller.{namespace}.svc.cluster.local:8080/webhooks/git")
            self.assertEqual(hook["config"]["secret"], "k" * 40)
            self.assertTrue(umgebung.asked[1].endswith(f"/{spec['workspaces']['controller']['webhookSecretName']}"))
            self.assertEqual(api.listen[f"/orgs/{repo.split('/')[0]}/teams"][0]["units_map"], {"repo.code": "write", "repo.pulls": "write"})
            ablage = f"fabrik/{spec['factory']}/{name}/argocd/argocd-deklaration"
            self.assertIn(ablage, umgebung.abgelegt)
            self.assertEqual(umgebung.scopes, ["read:repository"])
            self.assertEqual(api.da[f"/repos/{repo}/collaborators/argocd-deklaration/permission"], {"permission": "read"})
            # Repository-scoped token must be refused on GET /user (Forgejo 15) and accepted on GET /repos/<org>/<repo>.
            self.assertEqual(api.request("GET", "/user", token=umgebung.abgelegt[ablage])[0], 403)
            self.assertEqual(api.request("GET", f"/repos/{repo}", token=umgebung.abgelegt[ablage])[0], 200)
            written, issued = len(api.writes), umgebung.ausgestellt
            self.assertEqual(lauf(name, api, umgebung), 0)
            self.assertEqual(api.writes[written:], [])
            self.assertEqual(umgebung.ausgestellt, issued)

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

    def test_drift_is_repaired(self):
        for name in NAMES:
            spec, api, umgebung = bootstrap.installation(name), Forgejo(), Umgebung()
            lauf(name, api, umgebung)
            repo = spec["git"]["declarationRepo"]
            api.da[f"/repos/{repo}"]["private"] = False
            hook = api.listen[f"/repos/{repo}/hooks"][0]
            hook["config"]["content_type"], hook["events"] = "form", ["push"]
            written = len(api.writes)
            self.assertEqual(lauf(name, api, umgebung), 0)
            self.assertIn(("PATCH", f"/repos/{repo}", {"private": True}), api.writes[written:])
            self.assertEqual(hook["config"]["content_type"], "json")
            self.assertEqual(hook["events"], ["pull_request", "pull_request_review", "push"])

    def test_a_binary_value_is_read_like_a_string(self):
        for name in NAMES:
            api = Forgejo()
            wert = base64.b64encode(json.dumps({"current": "b" * 40}).encode()).decode()
            self.assertEqual(lauf(name, api, Umgebung(antwort={"SecretBinary": wert})), 0)
            repo = bootstrap.installation(name)["git"]["declarationRepo"]
            self.assertEqual(api.listen[f"/repos/{repo}/hooks"][0]["config"]["secret"], "b" * 40)

    def test_secrets_manager_failures_fail_the_run(self):
        for name in NAMES:
            for umgebung in (Umgebung(antwort="fehlt"), Umgebung(antwort={"SecretString": "{}"}), Umgebung(antwort={"x": 1}),
                             Umgebung(container=False)):
                api = Forgejo()
                self.assertEqual(lauf(name, api, umgebung), 1, umgebung.antwort)
                repo = bootstrap.installation(name)["git"]["declarationRepo"]
                self.assertNotIn(f"/repos/{repo}/hooks", api.listen)

    def test_rotate_replaces_tokens_and_the_webhook_key(self):
        for name in NAMES:
            spec, api, umgebung = bootstrap.installation(name), Forgejo(), Umgebung()
            lauf(name, api, umgebung)
            repo, ablage = spec["git"]["declarationRepo"], f"fabrik/{spec['factory']}/{name}/argocd/argocd-deklaration"
            alt = umgebung.abgelegt[ablage]
            umgebung.antwort = {"SecretString": json.dumps({"current": "n" * 40})}
            written = len(api.writes)
            self.assertEqual(lauf(name, api, umgebung, "--rotate"), 0)
            self.assertIn(("DELETE", "/admin/users/argocd-deklaration", None), api.writes[written:])
            self.assertNotEqual(umgebung.abgelegt[ablage], alt)
            self.assertEqual(api.da[f"/repos/{repo}/collaborators/argocd-deklaration/permission"], {"permission": "read"})
            self.assertEqual(api.listen[f"/repos/{repo}/hooks"][0]["config"]["secret"], "n" * 40)

    def test_rotate_refuses_a_technical_account_that_is_an_admin(self):
        for name in NAMES:
            api, umgebung = Forgejo(), Umgebung()
            lauf(name, api, umgebung)
            api.da["/users/argocd-deklaration"]["is_admin"] = True
            written = len(api.writes)
            self.assertEqual(lauf(name, api, umgebung, "--rotate"), 1)
            self.assertEqual([w for w in api.writes[written:] if w[0] == "DELETE"], [])

    def test_rotate_checks_everything_before_it_deletes(self):
        for name in NAMES:
            spec = bootstrap.installation(name)
            for falle in ("orgs", "repos", "schluessel"):
                api, umgebung = Forgejo(), Umgebung()
                lauf(name, api, umgebung)
                if falle == "schluessel":
                    umgebung.antwort = {"SecretString": "{}"}
                else:
                    api.listen[f"/users/argocd-deklaration/{falle}"] = [{"id": 1}]
                written = len(api.writes)
                self.assertEqual(lauf(name, api, umgebung, "--rotate"), 1, falle)
                self.assertEqual(api.writes[written:], [], falle)
                self.assertEqual(api.tokens.get(umgebung.abgelegt[f"fabrik/{spec['factory']}/{name}/argocd/argocd-deklaration"])[0], "argocd-deklaration")

    def test_a_plain_rerun_after_a_crash_in_the_rotation_issues_a_working_token(self):
        for name in NAMES:
            spec = bootstrap.installation(name)
            ablage = f"fabrik/{spec['factory']}/{name}/argocd/argocd-deklaration"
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
                self.assertNotIn(umgebung.abgelegt[ablage], api.tokens, crash)  # the stored token died with its account
                self.assertEqual(lauf(name, api, umgebung), 0, crash)
                self.assertEqual(api.tokens.get(umgebung.abgelegt[ablage])[0], "argocd-deklaration", crash)
                # Recovery must not leave orphaned tokens behind from a failed put-secret-value.
                self.assertEqual([t for t, (u, _) in api.tokens.items() if u == "argocd-deklaration"], [umgebung.abgelegt[ablage]], crash)
                self.assertFalse(orphaned & set(api.tokens), crash)

    def test_reissue_on_existing_account_revokes_stale_tokens(self):
        for name in NAMES:
            spec, api, umgebung = bootstrap.installation(name), Forgejo(), Umgebung()
            self.assertEqual(lauf(name, api, umgebung), 0)
            ablage = f"fabrik/{spec['factory']}/{name}/argocd/argocd-deklaration"
            old_token = umgebung.abgelegt[ablage]
            umgebung.abgelegt[ablage] = "0" * 40  # stored secret is dead while old_token still lives in Forgejo
            self.assertEqual(lauf(name, api, umgebung), 0)
            new_token = umgebung.abgelegt[ablage]
            self.assertNotEqual(new_token, old_token)
            self.assertNotIn(old_token, api.tokens)
            self.assertEqual([t for t, (u, _) in api.tokens.items() if u == "argocd-deklaration"], [new_token])
            written, issued = len(api.writes), umgebung.ausgestellt
            self.assertEqual(lauf(name, api, umgebung), 0)
            self.assertEqual(api.writes[written:], [])
            self.assertEqual(umgebung.ausgestellt, issued)

    def test_dry_run_of_a_rotation_plans_the_account_again(self):
        for name in NAMES:
            api, umgebung = Forgejo(), Umgebung()
            lauf(name, api, umgebung)
            out = io.StringIO()
            umgebung.api = api
            with redirect_stdout(out), redirect_stderr(io.StringIO()):
                self.assertEqual(bootstrap.main([name, "--dry-run", "--rotate"], umgebung=umgebung, api=api), 0)
            self.assertIn("plan: DELETE /admin/users/argocd-deklaration", out.getvalue())
            self.assertIn("plan: POST /admin/users", out.getvalue())

    def test_dry_run_writes_nothing(self):
        for name in NAMES:
            api = Forgejo()
            self.assertEqual(lauf(name, api, Umgebung(), "--dry-run"), 0)
            self.assertEqual(api.writes, [])


if __name__ == "__main__":
    unittest.main()
