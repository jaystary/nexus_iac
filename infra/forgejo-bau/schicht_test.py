#!/usr/bin/env python3
"""The layer's part of bootstrap.py against a Forgejo that only remembers: the seed before the rule of main, the status
required once main holds installation.yaml, the team of /forgejo (plus headless probeUser membership), Argo CD's reading
account and the controller's Git status account with their tokens in Secrets Manager, the webhook signed with the key of
Secrets Manager, repairs of drift, failures of Secrets Manager, a second run that writes nothing, stale-token revocation on
re-issue, and rotation. Standard library only."""
import base64
import copy
import importlib.util
import io
import json
import pathlib
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("bootstrap", HERE / "bootstrap.py")
bootstrap = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bootstrap)


class Forgejo:
    def __init__(self, null_empty_lists=False):
        self.da, self.writes, self.listen, self.tokens, self.fehlt_bei = {}, [], {}, {}, None
        self.null_empty_lists = null_empty_lists

    def _rule_store(self, body):
        if not self.null_empty_lists:
            return body
        return {k: (None if isinstance(v, list) and not v else v) for k, v in body.items()}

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
            self.da[f"{path}/{body['rule_name']}"] = self._rule_store(body)
        elif "/branch_protections/" in path:
            self.da[path] = self._rule_store(body)
        elif path.endswith("/hooks"):
            self.listen.setdefault(path, []).append(dict(body, id=len(self.listen.get(path, [])) + 1))
        elif "/hooks/" in path:
            hooks = self.listen["/".join(teile[:-1])]
            next(h for h in hooks if h["id"] == int(teile[-1])).update(body)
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


class Umgebung:
    def __init__(self, antwort=None, container=True, missing_container=None):
        self.antwort = antwort if antwort is not None else {"SecretString": json.dumps({"current": "k" * 40})}
        self.container, self.missing_container = container, missing_container
        self.abgelegt, self.asked, self.api, self.ablegen_scheitert, self.scopes = {}, None, None, False, {}
        self.ausgestellt = 0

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

    def token_ausstellen(self, konto, scopes):
        self.scopes[konto] = scopes
        self.ausgestellt += 1
        token = f"{self.ausgestellt:x}" * 40
        self.api.tokens[token] = (konto, tuple(scopes))
        return token

    def ablegen(self, a, wert):
        if self.ablegen_scheitert:
            raise bootstrap.Fehler("secretsmanager put-secret-value failed")
        self.abgelegt[a["name"]] = wert


def lauf(name, api, umgebung, *args):
    umgebung.api = api
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = bootstrap.main([name, *args], umgebung=umgebung, api=api)
    combined = out.getvalue() + err.getvalue()
    for secret in ["k" * 40, "n" * 40, *umgebung.abgelegt.values()]:
        assert secret not in combined, "secret leaked to output"
    return rc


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
            team = [i for i, w in enumerate(api.writes) if w[1].endswith("/teams") and w[0] == "POST"]
            rule = [i for i, w in enumerate(api.writes) if w[1].endswith("/branch_protections")]
            self.assertEqual(len(seed), 1)
            self.assertLess(seed[0], rule[0])
            self.assertLess(team[0], rule[0])
            self.assertEqual(base64.b64decode(api.writes[seed[0]][2]["content"]), b"schema: workspaces/v1\ntombstones: []\n")
            self.assertTrue(api.da[f"/repos/{repo}"]["private"])
            regel = api.da[f"/repos/{repo}/branch_protections/main"]
            self.assertTrue(regel["apply_to_admins"] and not regel["enable_push"])
            self.assertTrue(regel["enable_merge_whitelist"])
            self.assertEqual(regel["merge_whitelist_usernames"], [])
            self.assertEqual(regel["merge_whitelist_teams"], ["deklaration"])
            self.assertFalse(regel["enable_status_check"])  # no installation.yaml on main yet: the first pull request merges by review
            hook = api.listen[f"/repos/{repo}/hooks"][0]
            namespace = spec["workspaces"]["controller"]["namespace"]
            self.assertEqual(hook["config"]["url"], f"http://workspace-controller.{namespace}.svc.cluster.local:8080/webhooks/git")
            self.assertEqual(hook["config"]["secret"], "k" * 40)
            self.assertTrue(umgebung.asked[1].endswith(f"/{spec['workspaces']['controller']['webhookSecretName']}"))
            self.assertEqual(api.listen[f"/orgs/{repo.split('/')[0]}/teams"][0]["units_map"], {"repo.code": "write", "repo.pulls": "write"})
            ablage_argo = f"fabrik/{spec['factory']}/{name}/argocd/argocd-deklaration"
            ablage_ctrl = f"fabrik/{spec['factory']}/{name}/{namespace}/git-token"
            self.assertIn(ablage_argo, umgebung.abgelegt)
            self.assertIn(ablage_ctrl, umgebung.abgelegt)
            self.assertEqual(umgebung.scopes, {"argocd-deklaration": ["read:repository"], "workspace-controller-git": ["write:repository"]})
            self.assertEqual(api.da[f"/repos/{repo}/collaborators/argocd-deklaration/permission"], {"permission": "read"})
            self.assertEqual(api.da[f"/repos/{repo}/collaborators/workspace-controller-git/permission"], {"permission": "write"})
            # Repository-scoped tokens must be refused on GET /user (Forgejo 15) and accepted on GET /repos/<org>/<repo>.
            for ablage in (ablage_argo, ablage_ctrl):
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
                             Umgebung(container=False), Umgebung(missing_container="/git-token")):
                api = Forgejo()
                self.assertEqual(lauf(name, api, umgebung), 1, umgebung.antwort)
                repo = bootstrap.installation(name)["git"]["declarationRepo"]
                self.assertNotIn(f"/repos/{repo}/hooks", api.listen)

    def test_rotate_replaces_tokens_and_the_webhook_key(self):
        for name in NAMES:
            spec, api, umgebung = bootstrap.installation(name), Forgejo(), Umgebung()
            lauf(name, api, umgebung)
            repo = spec["git"]["declarationRepo"]
            ns = spec["workspaces"]["controller"]["namespace"]
            ablage_argo = f"fabrik/{spec['factory']}/{name}/argocd/argocd-deklaration"
            ablage_ctrl = f"fabrik/{spec['factory']}/{name}/{ns}/git-token"
            alt_argo, alt_ctrl = umgebung.abgelegt[ablage_argo], umgebung.abgelegt[ablage_ctrl]
            umgebung.antwort = {"SecretString": json.dumps({"current": "n" * 40})}
            written = len(api.writes)
            self.assertEqual(lauf(name, api, umgebung, "--rotate"), 0)
            self.assertIn(("DELETE", "/admin/users/argocd-deklaration", None), api.writes[written:])
            self.assertIn(("DELETE", "/admin/users/workspace-controller-git", None), api.writes[written:])
            self.assertNotEqual(umgebung.abgelegt[ablage_argo], alt_argo)
            self.assertNotEqual(umgebung.abgelegt[ablage_ctrl], alt_ctrl)
            self.assertEqual(api.da[f"/repos/{repo}/collaborators/argocd-deklaration/permission"], {"permission": "read"})
            self.assertEqual(api.da[f"/repos/{repo}/collaborators/workspace-controller-git/permission"], {"permission": "write"})
            self.assertEqual(api.listen[f"/repos/{repo}/hooks"][0]["config"]["secret"], "n" * 40)

    def test_rotate_refuses_a_technical_account_that_is_an_admin(self):
        for name in NAMES:
            for konto in ("argocd-deklaration", "workspace-controller-git"):
                api, umgebung = Forgejo(), Umgebung()
                lauf(name, api, umgebung)
                api.da[f"/users/{konto}"]["is_admin"] = True
                written = len(api.writes)
                self.assertEqual(lauf(name, api, umgebung, "--rotate"), 1, konto)
                self.assertEqual([w for w in api.writes[written:] if w[0] == "DELETE"], [], konto)

    def test_rotate_checks_everything_before_it_deletes(self):
        for name in NAMES:
            spec = bootstrap.installation(name)
            ns = spec["workspaces"]["controller"]["namespace"]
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
                self.assertEqual(api.tokens.get(umgebung.abgelegt[f"fabrik/{spec['factory']}/{name}/argocd/argocd-deklaration"])[0], "argocd-deklaration")
                self.assertEqual(api.tokens.get(umgebung.abgelegt[f"fabrik/{spec['factory']}/{name}/{ns}/git-token"])[0], "workspace-controller-git")

    def test_a_plain_rerun_after_a_crash_in_the_rotation_issues_a_working_token(self):
        for name in NAMES:
            spec = bootstrap.installation(name)
            ns = spec["workspaces"]["controller"]["namespace"]
            ablage = f"fabrik/{spec['factory']}/{name}/argocd/argocd-deklaration"
            ablage_ctrl = f"fabrik/{spec['factory']}/{name}/{ns}/git-token"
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
                self.assertNotIn(umgebung.abgelegt[ablage], api.tokens, crash)  # the stored tokens died with their accounts
                self.assertNotIn(umgebung.abgelegt[ablage_ctrl], api.tokens, crash)
                self.assertEqual(lauf(name, api, umgebung), 0, crash)
                self.assertEqual(api.tokens.get(umgebung.abgelegt[ablage])[0], "argocd-deklaration", crash)
                self.assertEqual(api.tokens.get(umgebung.abgelegt[ablage_ctrl])[0], "workspace-controller-git", crash)
                # Recovery must not leave orphaned tokens behind from a failed put-secret-value.
                self.assertEqual([t for t, (u, _) in api.tokens.items() if u == "argocd-deklaration"], [umgebung.abgelegt[ablage]], crash)
                self.assertEqual([t for t, (u, _) in api.tokens.items() if u == "workspace-controller-git"], [umgebung.abgelegt[ablage_ctrl]], crash)
                self.assertFalse(orphaned & set(api.tokens), crash)

    def test_reissue_on_existing_account_revokes_stale_tokens(self):
        for name in NAMES:
            spec = bootstrap.installation(name)
            ns = spec["workspaces"]["controller"]["namespace"]
            targets = [
                ("argocd-deklaration", f"fabrik/{spec['factory']}/{name}/argocd/argocd-deklaration"),
                ("workspace-controller-git", f"fabrik/{spec['factory']}/{name}/{ns}/git-token"),
            ]
            for konto, ablage in targets:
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
        spec = copy.deepcopy(bootstrap.installation(NAMES[0]))
        spec["lebensdauer"] = "2027-01-01"
        spec["identity"]["probeUser"] = {"name": "probe-bot", "groups": ["/forgejo", "/werk/alpha/admin"]}
        api, umgebung = Forgejo(), Umgebung()
        with mock.patch.object(bootstrap, "installation", return_value=spec):
            # Dry-run writes nothing and plans probe-bot creation + team membership.
            self.assertEqual(lauf(NAMES[0], api, umgebung, "--dry-run"), 0)
            self.assertEqual(api.writes, [])
            # Real run creates non-admin probe-bot and adds it to team deklaration (id 7).
            self.assertEqual(lauf(NAMES[0], api, umgebung), 0)
            self.assertIn("/users/probe-bot", api.da)
            self.assertIn("/teams/7/members/probe-bot", api.da)
            # Second run writes nothing and issues zero new tokens.
            written, issued = len(api.writes), umgebung.ausgestellt
            self.assertEqual(lauf(NAMES[0], api, umgebung), 0)
            self.assertEqual(api.writes[written:], [])
            self.assertEqual(umgebung.ausgestellt, issued)
            # --rotate rotates technical accounts only; probe-bot is preserved.
            written = len(api.writes)
            self.assertEqual(lauf(NAMES[0], api, umgebung, "--rotate"), 0)
            self.assertNotIn(("DELETE", "/admin/users/probe-bot", None), api.writes[written:])
            self.assertIn("/users/probe-bot", api.da)
            # An admin probe-bot is refused.
            api.da["/users/probe-bot"]["is_admin"] = True
            self.assertEqual(lauf(NAMES[0], api, umgebung), 1)
        # probeUser colliding with the Forgejo organisation name is refused (exit 2).
        org = spec["git"]["declarationRepo"].split("/", 1)[0]
        bad_spec = copy.deepcopy(spec)
        bad_spec["identity"]["probeUser"] = {"name": org, "groups": ["/forgejo"]}
        with mock.patch.object(bootstrap, "installation", return_value=bad_spec):
            self.assertEqual(lauf(NAMES[0], Forgejo(), Umgebung()), 2)

    def test_probe_user_skipped_for_permanent_installation_or_without_forgejo_group(self):
        base = copy.deepcopy(bootstrap.installation(NAMES[0]))
        cases = [
            ("dauerhaft", {"name": "probe-bot", "groups": ["/forgejo"]}),
            ("2027-01-01", {"name": "probe-bot", "groups": ["/werk/alpha/admin"]}),
        ]
        for lebensdauer, probe_user in cases:
            spec = copy.deepcopy(base)
            spec["lebensdauer"] = lebensdauer
            spec["identity"]["probeUser"] = probe_user
            api, umgebung = Forgejo(), Umgebung()
            with mock.patch.object(bootstrap, "installation", return_value=spec):
                self.assertEqual(lauf(NAMES[0], api, umgebung), 0)
                self.assertNotIn("/users/probe-bot", api.da)
                self.assertNotIn("/teams/7/members/probe-bot", api.da)

    def test_dry_run_of_a_rotation_plans_the_account_again(self):
        for name in NAMES:
            api, umgebung = Forgejo(), Umgebung()
            lauf(name, api, umgebung)
            out = io.StringIO()
            umgebung.api = api
            with redirect_stdout(out), redirect_stderr(io.StringIO()):
                self.assertEqual(bootstrap.main([name, "--dry-run", "--rotate"], umgebung=umgebung, api=api), 0)
            self.assertIn("plan: DELETE /admin/users/argocd-deklaration", out.getvalue())
            self.assertIn("plan: DELETE /admin/users/workspace-controller-git", out.getvalue())
            self.assertIn("plan: POST /admin/users", out.getvalue())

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
        base = copy.deepcopy(bootstrap.installation(NAMES[0]))
        self.assertNotIn("core", base)
        # Standalone omits nexus-kernel-git completely.
        api_std, umg_std = Forgejo(), Umgebung()
        self.assertEqual(lauf(NAMES[0], api_std, umg_std), 0)
        self.assertNotIn("/users/nexus-kernel-git", api_std.da)

        # With spec.core declared, bootstrap creates read-only nexus-kernel-git -> core/forge-token, verifies idempotence and rotation.
        spec = copy.deepcopy(base)
        spec["core"] = {"kernelAudience": "nexus-kernel"}
        repo = spec["git"]["declarationRepo"]
        ablage_kern = f"fabrik/{spec['factory']}/{NAMES[0]}/core/forge-token"
        api, umg = Forgejo(), Umgebung()
        with mock.patch.object(bootstrap, "installation", return_value=spec):
            self.assertEqual(lauf(NAMES[0], api, umg), 0)
            self.assertIn(ablage_kern, umg.abgelegt)
            self.assertEqual(umg.scopes["nexus-kernel-git"], ["read:repository"])
            self.assertEqual(api.da[f"/repos/{repo}/collaborators/nexus-kernel-git/permission"], {"permission": "read"})
            self.assertEqual(api.request("GET", f"/repos/{repo}", token=umg.abgelegt[ablage_kern])[0], 200)
            written, issued = len(api.writes), umg.ausgestellt
            self.assertEqual(lauf(NAMES[0], api, umg), 0)
            self.assertEqual(api.writes[written:], [])
            self.assertEqual(umg.ausgestellt, issued)
            old_kern = umg.abgelegt[ablage_kern]
            self.assertEqual(lauf(NAMES[0], api, umg, "--rotate"), 0)
            self.assertNotEqual(umg.abgelegt[ablage_kern], old_kern)
            self.assertIn(("DELETE", "/admin/users/nexus-kernel-git", None), api.writes[written:])
            # probeUser colliding with nexus-kernel-git is refused (exit 2).
            bad = copy.deepcopy(spec)
            bad["lebensdauer"] = "2027-01-01"
            bad["identity"]["probeUser"] = {"name": "nexus-kernel-git", "groups": ["/forgejo"]}
        with mock.patch.object(bootstrap, "installation", return_value=bad):
            self.assertEqual(lauf(NAMES[0], Forgejo(), Umgebung()), 2)


if __name__ == "__main__":
    unittest.main()
