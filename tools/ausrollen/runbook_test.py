#!/usr/bin/env python3
"""The runbook names only what exists: every `make <target>` in a command of tools/ausrollen/ausserhalb-iac.md is a
target of the Makefile it reads, and every repository path in one of its commands (a fenced block, or an inline code span with a space in it)
is a file or directory of this checkout. A placeholder `<...>` stands for any name, `{a,b}` for each of its parts. A6.1 tags
every layer artifact with the pinned commit."""

import itertools
import pathlib
import re
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
RUNBOOK = "tools/ausrollen/ausserhalb-iac.md"
TARGET = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)\s*:(?![=])", re.MULTILINE)
# make, its options (`-C <dir>` read apart) and variables, then the target.
MAKE = re.compile(r"(?<![\w-])make((?:\s+(?:-C\s*\S+|-\S+|[A-Za-z_]\w*=\S*))*)\s+([a-z][a-z0-9_-]*)")
CHDIR = re.compile(r"-C\s*(\S+)")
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


def makes(lines):
    """(directory of the Makefile, target) of every make call in lines; a directory outside this tree is left out."""
    calls = set()
    for line in lines:
        for options, target in MAKE.findall(line):
            chdir = CHDIR.findall(options)
            directory = chdir[-1].rstrip("/") if chdir else "."
            if PATH.fullmatch(directory) or directory == ".":
                calls.add((directory, target))
    return calls


def findings(root):
    """Missing targets and paths, and how many make calls and paths were read."""
    lines = commands((root / RUNBOOK).read_text(encoding="utf-8"))
    calls = makes(lines)
    paths = {p.rstrip(".") for line in lines for p in PATH.findall(line)}
    found = []
    for directory, target in sorted(calls):
        makefile = root / directory / "Makefile"
        if not makefile.is_file() or target not in TARGET.findall(makefile.read_text(encoding="utf-8")):
            found.append(f"make {target}: no such target in {(pathlib.Path(directory) / 'Makefile').as_posix()}")
    for path in sorted(paths):
        if not all(next(root.glob(g.rstrip("/")), None) for g in expand(path)):
            found.append(f"{path}: no such file or directory")
    return found, len(calls), len(paths)


class RunbookTest(unittest.TestCase):
    def test_the_runbook_names_only_what_exists(self):
        found, calls, paths = findings(ROOT)
        self.assertEqual(found, [])
        # A broken parse of the fences would read nothing and pass.
        self.assertTrue(calls and paths)

    def test_a_missing_target_or_path_is_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / "tools/ausrollen").mkdir(parents=True)
            (root / "infra/a").mkdir(parents=True)
            (root / "infra/a/nordwind.yaml").write_text("")
            (root / "Makefile").write_text("ausrollen:\n\ttrue\n")
            (root / RUNBOOK).write_text(
                "Run `TG_FILTER=./infra/b make ausrollen INSTALLATION=<installation>` and `make weg`; `infra/gone/` is prose.\n"
                "To make sure, read it. `make -j2 V=1 fort` and `make -C infra/a pruefen` and `make -C $LAYER_DIR test`\n"
                "```sh\npython3 infra/a/check.py infra/a/<installation>.yaml $DIR/infra/elsewhere.py\n```\n")
            self.assertEqual(findings(root), (["make fort: no such target in Makefile",
                                               "make weg: no such target in Makefile",
                                               "make pruefen: no such target in infra/a/Makefile",
                                               "infra/a/check.py: no such file or directory",
                                               "infra/b: no such file or directory"], 4, 4))

    def test_a61_pushes_every_layer_artifact_under_the_pinned_commit(self):
        # ECR's layer repositories are immutable and the layer keeps a chart's version while its content changes, so each
        # tag carries the pin's commit: a changed chart can never meet an existing tag (docs/SPEC.md 4.6).
        text = (ROOT / RUNBOOK).read_text(encoding="utf-8")
        block = text.split("### A6.1 ", 1)[1].split("\n```sh\n", 1)[1].split("\n```\n", 1)[0]
        self.assertIn("LAYER_COMMIT=$(jq -r .commit infra/installation/schema/PIN.json)", block)
        self.assertIn("C7=$(printf '%s' \"$LAYER_COMMIT\" | cut -c1-7)", block)
        self.assertIn('CTRL_TAG="$INST_VER"', block)
        self.assertIn('TW_TAG="$TW_VER"', block)
        for chart, var in (
            ("installation", "INST_VER"),
            ("boundary", "BND_VER"),
            ("adapter", "ADP_VER"),
            ("scheduler", "SCH_VER"),
            ("terminal-workbench", "TW_VER"),
        ):
            with self.subTest(chart=chart):
                self.assertRegex(block, rf'{var}="\$\(awk [^\n]*charts/{chart}/Chart\.yaml"\)-\$C7"')
                self.assertIn(f'helm package "$LAYER_DIR/charts/{chart}" --version "${var}"', block)
                self.assertIn(f'"$WORK/charts/{chart}-${var}.tgz"', block)
        self.assertEqual(block.count("helm package "), 5)
        # Optional adapter/scheduler/terminal-workbench ECR repository checks must distinguish
        # RepositoryNotFoundException from real AWS errors before pushing, and reruns at the same layer pin
        # must skip already-present immutable tags via ImageNotFoundException.
        self.assertIn("RepositoryNotFoundException", block)
        self.assertLess(block.index("RepositoryNotFoundException"), block.index("crane push "))
        for repo_var in ("ADAPTER_REPO", "SCHEDULER_REPO", "TW_IMG_REPO", "TW_CHART_REPO", "DW_IMG_REPO", "CODEX_IMG_REPO"):
            self.assertIn(f'ecr_repo_present "${repo_var}"', block)
        self.assertIn("ImageNotFoundException", block)
        # Multi-arch terminal-workbench, desktop-workbench, and terminal-session-codex build and post-push index verification (linux/amd64 + linux/arm64).
        self.assertIn("--platform linux/amd64,linux/arm64 --provenance=false --sbom=false", block)
        self.assertIn('"$LAYER_DIR/tools/terminal-workbench/Containerfile"', block)
        self.assertIn('"$LAYER_DIR/tools/desktop-workbench/Containerfile"', block)
        self.assertIn('"$LAYER_DIR/tools/terminal-workbench/Containerfile.desktop"', block)
        self.assertIn('"$LAYER_DIR/tools/terminal-session-codex/Containerfile"', block)
        self.assertIn('"$LAYER_DIR/tools/terminal-workbench/Containerfile.codex"', block)
        self.assertIn('crane manifest "$TW_IMG_REF@$TW_IMG_DIGEST"', block)
        self.assertIn('[ "$TW_PLATFORMS" = "linux/amd64,linux/arm64" ]', block)
        self.assertIn('crane manifest "$DW_IMG_REF@$DW_IMG_DIGEST"', block)
        self.assertIn('[ "$DW_PLATFORMS" = "linux/amd64,linux/arm64" ]', block)
        self.assertIn('crane manifest "$CODEX_IMG_REF@$CODEX_IMG_DIGEST"', block)
        self.assertIn('[ "$CODEX_PLATFORMS" = "linux/amd64,linux/arm64" ]', block)
        self.assertIn("terminalWorkbenchChart: %s@%s\\nterminalWorkbench.image: %s@%s (%s)\\n", block)
        self.assertIn("desktopWorkbench.image: %s@%s (%s)\\n", block)
        self.assertIn("terminalSessionCodex.image: %s@%s (%s)\\n", block)
        # Verify the A6.1 shell snippet parses cleanly with bash -n (substituting doc placeholders like <installation>).
        syntax_input = re.sub(r"<[A-Za-z0-9_-]+>", "placeholder", block)
        syntax = subprocess.run(["bash", "-n"], input=syntax_input, text=True, capture_output=True, check=False)
        self.assertEqual(syntax.returncode, 0, syntax.stderr)


if __name__ == "__main__":
    unittest.main()
