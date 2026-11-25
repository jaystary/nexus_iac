#!/usr/bin/env python3
"""Verify infra/cell-addons builds the declaration repository URL in one local matching infra/zentrale/wurzel."""
import pathlib
import re
import unittest

HERE = pathlib.Path(__file__).resolve().parent
WURZEL = HERE.parent / "zentrale" / "wurzel" / "main.tf"
HOST = HERE / "host.tf"
INSTALLATION = HERE / "installation.tf"


class DeclarationRepoUrlConsistency(unittest.TestCase):
    def test_cell_addons_declaration_url_matches_zentrale_wurzel(self):
        wurzel = WURZEL.read_text(encoding="utf-8")
        host = HOST.read_text(encoding="utf-8")
        inst = INSTALLATION.read_text(encoding="utf-8")

        forgejo_url = re.search(r'^\s*forgejo_url\s*=\s*"([^"]+)"', wurzel, re.M)
        self.assertIsNotNone(forgejo_url, "forgejo_url local not found in infra/zentrale/wurzel/main.tf")
        wurzel_out = re.search(
            r'output\s+"declaration_repo_url"\s*\{[^}]*value\s*=\s*"\$\{local\.forgejo_url\}([^"]+)"',
            wurzel,
            re.S,
        )
        self.assertIsNotNone(wurzel_out, "declaration_repo_url output format not found in infra/zentrale/wurzel/main.tf")
        expected = f"{forgejo_url.group(1)}{wurzel_out.group(1)}"

        host_local = re.search(
            r'^\s*declaration_repo_url\s*=.*\?\s*"([^"]+)"\s*:\s*null\s*$',
            host,
            re.M,
        )
        self.assertIsNotNone(host_local, "declaration_repo_url local not found in infra/cell-addons/host.tf")
        self.assertEqual(host_local.group(1), expected)

        # No hardcoded Forgejo URL left in AppProject sourceRepos or installation.tf; both read local.declaration_repo_url.
        self.assertEqual(len(re.findall(r"https://forgejo\.zentrale\.svc\.cluster\.local", host)), 1)
        self.assertEqual(len(re.findall(r"https://forgejo\.zentrale\.svc\.cluster\.local", inst)), 0)
        self.assertIn("local.declaration_repo_url", host.split("sourceRepos", 1)[1])
        self.assertIn("local.declaration_repo_url", inst)


if __name__ == "__main__":
    unittest.main()
