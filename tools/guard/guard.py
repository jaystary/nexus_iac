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
# The tag of an image pinned by digest (`:<tag>@sha256:`) may carry a build timestamp of twelve digits; no account number.
IMAGE_TAG = re.compile(r":[A-Za-z0-9._-]+@sha256:")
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
                for match in pattern.finditer(line):
                    hit = match.group()
                    if rule == "account" and (hit == PLACEHOLDER or any(
                            tag.start() < match.start() and match.end() < tag.end() for tag in IMAGE_TAG.finditer(line))):
                        continue
                    by_file = counts.setdefault(rule, {})
                    by_file[rel] = by_file.get(rel, 0) + 1
                    lines.append((rel, number, rule, hit))
    return counts, lines


TESTING_DOC = "docs/testing.md"
# The record every method table row that claims a test on AWS cites (issue #74).
PROBE_RECORD = "probe-runs.md"
# Non-checking targets of Makefile (toolchain fetch, registry mirror, golden rewriter).
EXCLUDED_MAKE_TARGETS = frozenset({"toolchain", "spiegel", "host-golden"})


def _workflow_jobs(yaml_text):
    jobs, in_jobs = [], False
    for line in yaml_text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent == 0:
            in_jobs = stripped == "jobs:" or stripped.startswith("jobs: ")
            continue
        if in_jobs and indent == 2 and stripped.endswith(":"):
            key = stripped[:-1].strip()
            if key and " " not in key:
                jobs.append(key)
    return jobs


def _pre_ci_recipes(mk_text):
    """Non-comment tab-indented recipe lines of the `pre-ci` target."""
    recipes, in_pre_ci = [], False
    for line in mk_text.splitlines():
        if line.startswith("\t"):
            if in_pre_ci and not line.lstrip().startswith(("#", "@#")):
                recipes.append(line)
            continue
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        m = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)\s*:(?![=])", line)
        in_pre_ci = bool(m and m.group(1) == "pre-ci")
    return recipes


def check_testing_doc(root):
    """Ensure docs/testing.md covers every CI job, Makefile target, .tftest.hcl, and pre-ci test file, and that every
    row claiming a test on AWS cites the probe record."""
    wf_dir = root / ".github/workflows"
    makefile = root / "Makefile"
    doc_path = root / TESTING_DOC
    if not (wf_dir.is_dir() or makefile.is_file() or doc_path.is_file()):
        return []
    if not doc_path.is_file():
        return [f"{TESTING_DOC}:0: testing-doc: missing testing documentation"]

    in_table = False
    where_col = cmd_col = job_col = claim_col = None
    where_paths, job_tokens, make_refs = set(), set(), set()
    uncited = []
    for line in doc_path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            if in_table:
                break
            continue
        cols = [c.strip() for c in stripped.strip("|").split("|")]
        if not in_table:
            if "Command" in cols and "CI job" in cols:
                in_table = True
                where_col = cols.index("Where") if "Where" in cols else None
                cmd_col = cols.index("Command")
                job_col = cols.index("CI job")
                claim_col = cols.index("Claim") if "Claim" in cols else None
            continue
        if all(c and set(c) <= {"-", ":"} for c in cols):
            continue
        if claim_col is not None and claim_col < len(cols) and cols[claim_col].startswith("Tested on AWS") \
                and PROBE_RECORD not in stripped:
            uncited.append(cols[0])
        if where_col is not None and where_col < len(cols):
            for span in re.findall(r"`([^`]+)`", cols[where_col]):
                norm = span.strip().rstrip("/")
                if norm:
                    where_paths.add(norm)
                    if "/" in norm:
                        where_paths.add(Path(norm).parent.as_posix())
        if cmd_col is not None and cmd_col < len(cols):
            make_refs.update(re.findall(r"\bmake\s+([A-Za-z0-9._-]+)", cols[cmd_col]))
        if job_col is not None and job_col < len(cols):
            for span in re.findall(r"`([^`]+)`", cols[job_col]):
                if re.fullmatch(r"[A-Za-z0-9_-]+", span):
                    job_tokens.add(span)

    if not in_table:
        return [f"{TESTING_DOC}:0: testing-doc: no method table with Command and CI job columns"]

    errors = [f"{TESTING_DOC}:0: testing-doc: row `{m}` claims a test on AWS and does not cite `docs/{PROBE_RECORD}`" for m in uncited]
    if wf_dir.is_dir():
        for wf in sorted(wf_dir.iterdir()):
            if wf.is_file() and wf.suffix in {".yml", ".yaml"}:
                jobs = _workflow_jobs(wf.read_text(encoding="utf-8"))
                if not jobs:
                    errors.append(f".github/workflows/{wf.name}:0: testing-doc: workflow defines no parseable jobs")
                for job in jobs:
                    if job not in job_tokens:
                        errors.append(f"{TESTING_DOC}:0: testing-doc: method table omits CI job `{job}` from `{wf.name}`")

    if makefile.is_file():
        mk_text = makefile.read_text(encoding="utf-8")
        all_targets = set(re.findall(r"^([A-Za-z0-9][A-Za-z0-9._-]*)\s*:(?![=])", mk_text, re.MULTILINE))
        for target in sorted(all_targets - EXCLUDED_MAKE_TARGETS):
            if target not in make_refs:
                errors.append(f"{TESTING_DOC}:0: testing-doc: method table omits `make {target}` in `Command`")
        for ref in sorted(make_refs):
            if ref not in all_targets:
                errors.append(f"{TESTING_DOC}:0: testing-doc: method table names unknown target `make {ref}`")
        pre_ci_recipes = _pre_ci_recipes(mk_text)
        for rel in files(root):
            if rel.endswith("_test.py") or (Path(rel).name.startswith("test_") and rel.endswith(".py")):
                if not any(rel in line for line in pre_ci_recipes):
                    errors.append(f"Makefile:0: testing-doc: test file `{rel}` is not in `pre-ci` recipe")

    for rel in files(root):
        if rel.endswith(".tftest.hcl") and rel not in where_paths and Path(rel).parent.as_posix() not in where_paths:
            errors.append(f"{TESTING_DOC}:0: testing-doc: method table omits `{rel}`")
    return errors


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
        doc_errors = check_testing_doc(root)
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
    for err in doc_errors:
        print(err)
    if grown or doc_errors:
        if grown:
            print(f"guard: {len(grown)} file(s) above the baseline", file=sys.stderr)
        if doc_errors:
            print(f"guard: {len(doc_errors)} testing-doc finding(s)", file=sys.stderr)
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
