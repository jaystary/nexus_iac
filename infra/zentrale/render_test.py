#!/usr/bin/env python3
"""Renders the chart infra/zentrale for every installation with a Zentrale input, with the values infra/zentrale/wurzel
passes (what the root reads back from AWS is invented here), and checks what issue A5 promises of the release.

    python3 infra/zentrale/render_test.py

Needs helm on PATH (make pre-ci puts the pinned one there). Standard library only.
"""
import importlib.util
import json
import pathlib
import re
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
CHART = ROOT / "infra" / "zentrale"


def _check():
    spec = importlib.util.spec_from_file_location("installationen_check", ROOT / "infra" / "installationen" / "check.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def values(name):
    """The values of local.zentrale_values in wurzel/main.tf for the manifest of the installation."""
    check = _check()
    spec = check.parse_yaml((ROOT / "infra" / "installationen" / f"{name}.yaml").read_text(encoding="utf-8"))["spec"]
    eingabe = check.parse_yaml((CHART / "eingabe" / f"{name}.yaml").read_text(encoding="utf-8"))
    registry = f"{spec['account']}.dkr.ecr.{spec['region']}.amazonaws.com/{spec.get('registry', {}).get('pfad', '')}".rstrip("/")
    return {
        "phase": "applications",
        "registry": registry,
        "factory": spec["factory"],
        "bootstrapImage": f"{registry}/{eingabe['bootstrapImage']}",
        "identity": {"realm": spec["identity"]["realm"], "host": spec["eintritt"]["identityHost"]},
        "forgejoWebhookHosts": [f"workspace-controller.{spec['workspaces']['controller']['namespace']}.svc.cluster.local"],
        "controllerNamespace": spec["workspaces"]["controller"]["namespace"],
        "datenbank": {
            "host": f"{name}-zentrale.abcdefghijkl.{spec['region']}.rds.amazonaws.com",
            "masterSecretARN": f"arn:aws:secretsmanager:{spec['region']}:{spec['account']}:secret:rds!db-abcdefab-abcd-4abc-8abc-abcdefabcdef-AbCdEf",
            "netzCIDR": spec["netz"]["cidr"],
            "caPEM": (ROOT / "infra" / "datenbank" / "rds-ca" / f"{spec['region']}-bundle.pem").read_text(encoding="utf-8"),
            "rollenSQL": (ROOT / "infra" / "datenbank" / "bootstrap.sql").read_text(encoding="utf-8"),
        },
        "grundlageNetz": True,
        "forgejoAdmin": {"enabled": True, "apiServiceIP": spec["netz"]["serviceCidr"].split("/")[0].rsplit(".", 1)[0] + ".1", "netzCIDR": spec["netz"]["cidr"]},
    }


def render(name, **override):
    with tempfile.TemporaryDirectory() as tmp:
        path = pathlib.Path(tmp) / "values.json"
        path.write_text(json.dumps(dict(values(name), **override)), encoding="utf-8")
        done = subprocess.run(["helm", "template", "zentrale", str(CHART), "--namespace", "zentrale", "--values", str(path)],
                              capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise AssertionError(done.stderr)
    return [doc for doc in re.split(r"(?m)^---\s*$", done.stdout) if doc.strip()]


def kind_name(doc):
    kind = re.search(r"(?m)^kind: (\S+)", doc)
    name = re.search(r"(?m)^metadata:\n(?:  .*\n)*?  name: \"?([^\"\n]+)", doc)
    return (kind.group(1) if kind else "", name.group(1) if name else "")


class Render(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.names = sorted(p.stem for p in (CHART / "eingabe").glob("*.yaml"))
        cls.docs = {name: render(name) for name in cls.names}

    def test_an_example_exists(self):
        self.assertTrue(self.names)

    def test_keycloak_runs_two_pods_in_one_cache_cluster(self):
        for name, docs in self.docs.items():
            keycloak = [d for d in docs if kind_name(d) == ("Deployment", "keycloak")]
            self.assertEqual(len(keycloak), 1, name)
            host = values(name)["identity"]["host"]
            self.assertRegex(keycloak[0], r"(?m)^  replicas: 2$")
            self.assertIn("{name: KC_CACHE, value: ispn}", keycloak[0])
            self.assertIn(f'{{name: KC_HOSTNAME, value: "https://{host}:8443"}}', keycloak[0])
            self.assertRegex(keycloak[0], r"(?m)^      automountServiceAccountToken: true$")

    def test_only_keycloak_mounts_a_service_account_token_by_default(self):
        for name, docs in self.docs.items():
            mounting = [kind_name(d) for d in docs if re.search(r"(?m)^\s*automountServiceAccountToken: true$", d)]
            self.assertEqual(mounting, [("Deployment", "keycloak")], name)

    def test_the_certificate_carries_identity_host_and_service_name(self):
        for name, docs in self.docs.items():
            tls = [d for d in docs if kind_name(d) == ("Certificate", "keycloak-tls")]
            self.assertEqual(len(tls), 1, name)
            self.assertIn("    - keycloak.zentrale.svc.cluster.local\n", tls[0])
            self.assertIn(f"    - {values(name)['identity']['host']}\n", tls[0])

    def test_only_identity_git_and_their_database_roles_are_rendered(self):
        # An allowlist: an object of the Factory model (its Management Plane, its workflow engine, a database operator's
        # Cluster) has none of these names, and the issue's grep over this directory stays empty.
        ours = re.compile(r"^(keycloak|forgejo|datenbank-rollen|rds-ca|zentrale)(-|$)")
        for name, docs in self.docs.items():
            self.assertEqual([kind_name(d) for d in docs if not ours.match(kind_name(d)[1])], [], name)
            self.assertEqual([kind_name(d) for d in docs if kind_name(d)[0] in ("Cluster", "Database", "Pooler")], [], name)

    def test_images_come_from_the_registry_path(self):
        for name in self.names:
            registry = values(name)["registry"].split("/")[0] + "/nordwind"
            docs = render(name, registry=registry, bootstrapImage=values(name)["bootstrapImage"].replace(values(name)["registry"], registry, 1))
            images = re.findall(r"(?m)^\s*image: \"?([^\"\s]+)", "\n".join(docs))
            self.assertTrue(images, name)
            self.assertEqual([i for i in images if not i.startswith(f"{registry}/")], [], name)
            self.assertIn(f"{registry}/spiegel/quay.io/keycloak/keycloak:", "\n".join(images))

    def test_database_is_the_rds_instance(self):
        for name, docs in self.docs.items():
            host = values(name)["datenbank"]["host"]
            text = "\n---\n".join(docs)
            self.assertIn(f"jdbc:postgresql://{host}:5432/keycloak?sslmode=verify-full", text)
            self.assertIn(f"HOST = {host}:5432", text)
            self.assertNotIn("postgres-rw", text)
            self.assertEqual(len([d for d in docs if kind_name(d)[0] == "Job" and kind_name(d)[1].startswith("datenbank-rollen-")]), 1)


if __name__ == "__main__":
    unittest.main()
