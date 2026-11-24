#!/usr/bin/env python3
"""The layer's part of bootstrap.py against a Forgejo that only remembers: the rule of main requires the status of the
manifest, the webhook is signed with the key of Secrets Manager, and a second run writes nothing. Standard library only."""
import importlib.util
import json
import pathlib
import types
import unittest

HERE = pathlib.Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("bootstrap", HERE / "bootstrap.py")
bootstrap = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bootstrap)


class Forgejo:
    def __init__(self):
        self.da, self.writes = {}, []

    def request(self, method, path, body=None):
        path = path.split("?")[0]
        if method == "GET":
            if path.endswith("/hooks"):
                return 200, [v for k, v in self.da.items() if k.startswith(path + "/")]
            return (200, self.da[path]) if path in self.da else (404, None)
        self.writes.append((method, path, body))
        if path == "/orgs":
            self.da[f"/orgs/{body['username']}"] = body
        elif path.endswith("/repos"):
            self.da[f"/repos/{path.split('/')[2]}/{body['name']}"] = body
        elif path.endswith("/branch_protections"):
            self.da[f"{path}/{body['rule_name']}"] = body
        elif path.endswith("/hooks"):
            self.da[f"{path}/1"] = dict(body, id=1)
        return 201, None


class Umgebung:
    def sm(self, verb, name, eingabe=None):
        self.asked = (verb, name)
        return types.SimpleNamespace(returncode=0, stdout=json.dumps({"SecretString": json.dumps({"current": "k" * 40})}), stderr="")


class Schicht(unittest.TestCase):
    def test_each_installation_with_spec_git(self):
        names = [p.stem for p in sorted((HERE.parent / "installationen").glob("*.yaml")) if "git" in (bootstrap.installation(p.stem) or {})]
        self.assertTrue(names)
        for name in names:
            spec, api, umgebung = bootstrap.installation(name), Forgejo(), Umgebung()
            self.assertEqual(bootstrap.main([name], umgebung=umgebung, api=api), 0)
            repo = spec["git"]["declarationRepo"]
            rule = api.da[f"/repos/{repo}/branch_protections/main"]
            self.assertEqual(rule["status_check_contexts"], [f"{spec['git']['statusContext']}/check"])
            self.assertTrue(rule["enable_status_check"] and rule["apply_to_admins"] and not rule["enable_push"])
            hook = api.da[f"/repos/{repo}/hooks/1"]
            namespace = spec["workspaces"]["controller"]["namespace"]
            self.assertEqual(hook["config"]["url"], f"http://workspace-controller.{namespace}.svc.cluster.local:8080/webhooks/git")
            self.assertEqual(umgebung.asked[0], "get-secret-value")
            self.assertTrue(umgebung.asked[1].endswith(f"/{spec['workspaces']['controller']['webhookSecretName']}"))
            written = len(api.writes)
            self.assertEqual(written, 4)  # organisation, repository, rule, webhook
            self.assertEqual(bootstrap.main([name], umgebung=umgebung, api=api), 0)
            self.assertEqual(len(api.writes), written)


if __name__ == "__main__":
    unittest.main()
