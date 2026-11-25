#!/usr/bin/env python3
"""The runbook names only what exists: every `make <target>` of tools/ausrollen/ausserhalb-iac.md is a target of the
Makefile, and every repository path in one of its commands (a fenced block, or an inline code span with a space in it)
is a file or directory of this checkout. A placeholder `<...>` stands for any name, `{a,b}` for each of its parts."""

import itertools
import pathlib
import re
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
RUNBOOK = "tools/ausrollen/ausserhalb-iac.md"
TARGET = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)\s*:(?![=])", re.MULTILINE)
MAKE = re.compile(r"(?<![\w-])make ([a-z][a-z0-9_-]*)")
# A path of this repository starts at one of its top directories; one after `/`, `$` or `>` lies in another tree.
PATH = re.compile(r"(?<![\w./$>{-])(?:\./)?((?:infra|tools|docs|ledger)/[\w./<>{},*-]*[\w*>}/-])")


def commands(text):
    """Lines of fenced blocks and inline code spans that hold a space."""
    out, fenced = [], False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
        elif fenced:
            out.append(line)
        else:
            out.extend(span for span in re.findall(r"`([^`]+)`", line) if " " in span.strip())
    return out


def expand(path):
    """The globs a path stands for: placeholders become *, braces their parts."""
    path = re.sub(r"<[^<>]*>", "*", path)
    parts = re.split(r"\{([^{}]*)\}", path)
    for choice in itertools.product(*(p.split(",") for p in parts[1::2])):
        yield "".join(itertools.chain.from_iterable(itertools.zip_longest(parts[::2], choice, fillvalue="")))


def findings(root):
    text = (root / RUNBOOK).read_text(encoding="utf-8")
    targets = set(TARGET.findall((root / "Makefile").read_text(encoding="utf-8")))
    found = [f"make {t}: no such target in Makefile" for t in sorted(set(MAKE.findall(text)) - targets)]
    paths = {p.rstrip(".") for line in commands(text) for p in PATH.findall(line)}
    for path in sorted(paths):
        if not all(next(root.glob(g.rstrip("/")), None) for g in expand(path)):
            found.append(f"{path}: no such file or directory")
    return found


class RunbookTest(unittest.TestCase):
    def test_the_runbook_names_only_what_exists(self):
        self.assertEqual(findings(ROOT), [])

    def test_a_missing_target_or_path_is_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / "tools/ausrollen").mkdir(parents=True)
            (root / "infra/a").mkdir(parents=True)
            (root / "infra/a/nordwind.yaml").write_text("")
            (root / "Makefile").write_text("ausrollen:\n\ttrue\n")
            (root / RUNBOOK).write_text(
                "Run `TG_FILTER=./infra/b make ausrollen INSTALLATION=<installation>` and `make weg`; `infra/gone/` is prose.\n"
                "```sh\npython3 infra/a/check.py infra/a/<installation>.yaml $DIR/infra/elsewhere.py\n```\n")
            self.assertEqual(findings(root), ["make weg: no such target in Makefile",
                                              "infra/a/check.py: no such file or directory",
                                              "infra/b: no such file or directory"])


if __name__ == "__main__":
    unittest.main()
