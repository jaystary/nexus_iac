"""Access rule: every root whose Helm provider pulls a chart from an OCI registry logs in with an ephemeral ECR token.

The Helm provider 3.3.0 builds its registry client without the file of registry_config_path, so a root without its own
login pulls with whatever login the machine's Docker config holds (helm/provider.go line 608 at v3.3.0). The token must be
ephemeral, so that it never enters state or plan, and the unit must point HELM_CONFIG_HOME at its data directory, where
Helm saves the login. Reads files only."""

import pathlib
import re
import unittest

INFRA = pathlib.Path(__file__).resolve().parent
EPHEMERAL = re.compile(r'^ephemeral\s+"aws_ecr_authorization_token"\s+"([a-z0-9_]+)"', re.M)


def code(text):
    """The text without comment lines."""
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith(("#", "//")))


def block(text, opening):
    """The body of the first block that starts with opening, by brace count; None without one."""
    start = text.find(opening)
    if start < 0:
        return None
    depth, i = 0, text.index("{", start)
    for j in range(i, len(text)):
        depth += {"{": 1, "}": -1}.get(text[j], 0)
        if depth == 0:
            return text[i + 1 : j]
    return text[i + 1 :]


def problems(tf, unit):
    """What is missing in a root (its .tf code joined) and its unit (terragrunt.hcl) for a login to the registry."""
    helm = block(tf, 'provider "helm"')
    if helm is None or "oci://" not in tf:
        return []
    found = []
    tokens = EPHEMERAL.findall(tf)
    if not tokens:
        found.append('no ephemeral "aws_ecr_authorization_token"')
    if not any(re.search(rf"password\s*=\s*ephemeral\.aws_ecr_authorization_token\.{t}\.password", block(helm, "registries") or "") for t in tokens):
        found.append('provider "helm" has no registries entry with the ephemeral token as password')
    if "registry_config_path" in helm:
        found.append("registry_config_path is set, which the provider's registry client never reads")
    if not re.search(r"^\s*HELM_CONFIG_HOME\s*=", unit, re.M):
        found.append("the unit does not set HELM_CONFIG_HOME, so Helm saves the login in the person's home or keychain")
    return found


def roots():
    """Each directory under infra/ with a .tf file, outside data directories."""
    return sorted({p.parent for p in INFRA.rglob("*.tf") if ".terraform" not in p.parts})


def read(root):
    tf = code("\n".join(p.read_text(encoding="utf-8") for p in sorted(root.glob("*.tf"))))
    unit = root / "terragrunt.hcl"
    return tf, code(unit.read_text(encoding="utf-8")) if unit.exists() else ""


class HelmRegistryLogin(unittest.TestCase):
    def test_every_root_that_pulls_oci_charts_logs_in(self):
        for root in roots():
            with self.subTest(root=root.relative_to(INFRA).as_posix()):
                self.assertEqual(problems(*read(root)), [])

    def test_the_add_on_root_is_one_of_them(self):
        tf, _ = read(INFRA / "cell-addons")
        self.assertIn("oci://", tf)
        self.assertIsNotNone(block(tf, 'provider "helm"'))

    def test_a_root_without_the_login_fails(self):
        tf, unit = read(INFRA / "cell-addons")
        without = re.sub(r"registries\s*=\s*\[.*?\]\n", "", tf, count=1, flags=re.S)
        self.assertTrue(without != tf, "the planted fault removed no registries entry")
        self.assertIn('provider "helm" has no registries entry with the ephemeral token as password', problems(without, unit))
        self.assertTrue(problems(tf, unit.replace("HELM_CONFIG_HOME", "HELM_ELSEWHERE")))
        self.assertTrue(problems(tf.replace('provider "helm" {', 'provider "helm" {\n  registry_config_path = "x"'), unit))


if __name__ == "__main__":
    unittest.main()
