#!/usr/bin/env python3
"""The guard against private data and against names bound in code.

Usage: guard.py [--root DIR] [--baseline FILE] [--update]

Exit 0: every count equals the baseline. Exit 1: a finding, one per line on standard output as
`path:line: rule: text`, or a count below the baseline (lower it with --update). Exit 2: the
guard could not read its input. README.md says what each rule catches and what it cannot.
"""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

PLACEHOLDER = "999988887777"
# A 12-digit run inside a longer hex digest is no account number: no hex digit on either side.
RULES = {
    "account": re.compile(r"(?<![0-9A-Fa-f])[0-9]{12}(?![0-9A-Fa-f])"),
    "home-path": re.compile(r"/(?:Users|home)/[A-Za-z0-9._-]+"),
    # The names the starting material carries from the Cell model: the form of a Cell name (the
    # rule of infra/cell/no_name_literals_test.py), the first Factory, the Factory repository.
    "cell-name": re.compile(r"(?<![a-z0-9-])(?:bau|exp|prod)-[a-z]{2}(?:-[a-z]+)+-[0-9]+-[0-9]{2}(?![0-9])"),
    "factory-name": re.compile(r"(?<![A-Za-z0-9])pilot(?![A-Za-z0-9])"),
    "repo-name": re.compile(r"(?<![A-Za-z0-9])sfa(?![A-Za-z0-9])"),
}
# Prose under docs/ explains with these names; private data is refused there too.
NAME_RULES = {"cell-name", "factory-name", "repo-name"}
# Not read: the guard's own planted cases and its baseline.
OWN = "tools/guard/"
BINARY = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".webp", ".woff", ".woff2", ".ttf", ".otf", ".pdf", ".tgz", ".gz", ".zip"}


def files(root):
    """Every file git tracks or would add, as paths relative to root."""
    out = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                         capture_output=True, check=True).stdout
    return sorted(p for p in out.decode("utf-8").split("\0") if p and not p.startswith(OWN))


def scan(root):
    """({rule: {path: count}}, [(path, line, rule, text)]) of the tree."""
    counts, lines = {}, []
    for rel in files(root):
        path = root / rel
        if path.is_symlink():
            counts.setdefault("unreadable", {})[rel] = 1
            lines.append((rel, 0, "unreadable", "a symbolic link; the guard reads no target"))
            continue
        if not path.is_file():
            # Deleted in the working tree and not yet in the index: nothing to read.
            continue
        if path.suffix.lower() in BINARY:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError) as error:
            counts.setdefault("unreadable", {})[rel] = 1
            lines.append((rel, 0, "unreadable", type(error).__name__))
            continue
        for number, line in enumerate(text.splitlines(), 1):
            for rule, pattern in RULES.items():
                if rule in NAME_RULES and rel.startswith("docs/"):
                    continue
                for hit in pattern.findall(line):
                    if rule == "account" and hit == PLACEHOLDER:
                        continue
                    by_file = counts.setdefault(rule, {})
                    by_file[rel] = by_file.get(rel, 0) + 1
                    lines.append((rel, number, rule, hit))
    return counts, lines


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--update", action="store_true", help="lower the baseline to the counts found; never raises one")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    baseline_file = args.baseline or root / OWN / "baseline.json"
    try:
        baseline = json.loads(baseline_file.read_text(encoding="utf-8"))
        if not isinstance(baseline, dict) or not all(
                isinstance(by_file, dict) and all(isinstance(n, int) and n > 0 for n in by_file.values()) for by_file in baseline.values()):
            raise ValueError("not a map of rule to file to positive count")
        counts, lines = scan(root)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"guard: cannot read its input: {error}", file=sys.stderr)
        return 2

    grown = {(rule, rel) for rule, by_file in counts.items() for rel, n in by_file.items() if n > baseline.get(rule, {}).get(rel, 0)}
    stale = [(rule, rel, n, counts.get(rule, {}).get(rel, 0)) for rule, by_file in baseline.items() for rel, n in by_file.items()
             if counts.get(rule, {}).get(rel, 0) < n]
    for rel, number, rule, text in lines:
        if (rule, rel) in grown:
            print(f"{rel}:{number}: {rule}: {text}")
    for rule, rel in sorted(grown):
        print(f"{rel}: {rule}: {counts[rule][rel]} found, the baseline allows {baseline.get(rule, {}).get(rel, 0)}")
    if grown:
        print(f"guard: {len(grown)} file(s) above the baseline", file=sys.stderr)
        return 1
    if stale and args.update:
        baseline_file.write_text(json.dumps(counts, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        print(f"guard: baseline lowered in {len(stale)} place(s)", file=sys.stderr)
        return 0
    for rule, rel, allowed, found in stale:
        print(f"{rel}: {rule}: {found} found, the baseline still allows {allowed}; run guard.py --update")
    return 1 if stale else 0


if __name__ == "__main__":
    sys.exit(main())
