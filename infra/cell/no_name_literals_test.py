"""Spec 11 "VPC CNI" and "Cell als Eingabe" (E23.342, decision of the coordinator 18.11.2026), written by the test author
before the fix: no .tf file of infra/cell or infra/cell-module names a Cell, Factory or account as a literal outside
comments, so nothing a Cell does depends on its name, and no Cell renders the Strict network policy mode before the Strict
acceptance of Spec 11. Reads files only."""

import pathlib
import re
import unittest

HERE = pathlib.Path(__file__).resolve().parent
ROOTS = (HERE, HERE.parent / "cell-module")
# The form of a Cell name of the Cell model, the names the starting material carried; a regex for it inside a .tf file is
# no literal name and does not match.
CELL_NAME = re.compile(r"(?<![a-z0-9-])(?:bau|exp|prod)-[a-z]{2}(?:-[a-z]+)+-[0-9]+-[0-9]{2}(?![0-9])")
ACCOUNT = re.compile(r"(?<![0-9])[0-9]{12}(?![0-9])")
FACTORIES = HERE.parents[1] / "blaupause" / "factories"


def code_lines(path):
    """(number, code) of each line outside comments: # and // to the end of the line outside a string, /* */ blocks."""
    out, block = [], False
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if block:
            if "*/" not in line:
                continue
            line, block = line.split("*/", 1)[1], False
        if line.lstrip().startswith("/*"):
            block = "*/" not in line
            continue
        quotes, cut = 0, len(line)
        for i, c in enumerate(line):
            if c == '"' and (i == 0 or line[i - 1] != "\\"):
                quotes += 1
            elif quotes % 2 == 0 and (c == "#" or line.startswith("//", i)):
                cut = i
                break
        out.append((number, line[:cut]))
    return out


def tf_files():
    # infra/cell-module links most files to infra/cell; a link is checked once, through its target.
    return sorted({p.resolve() for root in ROOTS if root.is_dir() for p in root.glob("*.tf")})


def findings(pattern):
    return [f"{p.relative_to(HERE.parent).as_posix()}:{n}" for p in tf_files() for n, code in code_lines(p) if pattern.search(code)]


class NoNameLiterals(unittest.TestCase):
    def test_the_files_are_read(self):
        self.assertIn(HERE / "eks.tf", tf_files())
        self.assertIn(HERE / "experiment-acceptance.tf", tf_files())

    def test_comments_are_not_code(self):
        sample = HERE / "eks.tf"
        lines = dict(code_lines(sample))
        commented = [n for n, line in enumerate(sample.read_text(encoding="utf-8").splitlines(), 1) if line.lstrip().startswith("#")]
        self.assertTrue(commented)
        self.assertTrue(all(lines[n].strip() == "" for n in commented))

    def test_no_cell_name_is_a_literal(self):
        # Neither compared with local.name nor written into a value: what a Cell does comes from its manifest.
        self.assertEqual(findings(CELL_NAME), [])

    def test_no_account_number_is_a_literal(self):
        # The account comes from spec.account of the manifest.
        self.assertEqual(findings(ACCOUNT), [])

    def test_no_factory_name_is_a_literal_string(self):
        names = sorted(p.stem for p in FACTORIES.glob("*.yaml")) if FACTORIES.is_dir() else []
        if not names:
            self.skipTest("no Factory manifests beside this tree")
        self.assertEqual(findings(re.compile(r'"(?:' + "|".join(map(re.escape, names)) + r')"')), [])

    def test_no_cell_renders_the_strict_network_policy_mode(self):
        # Strict with no policy yet denies every pod: a new Cell cannot come up (Spec 11 "VPC CNI").
        self.assertEqual(findings(re.compile(r'"strict"', re.IGNORECASE)), [])


if __name__ == "__main__":
    unittest.main()
