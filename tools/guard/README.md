# The guard

`python3 tools/guard/guard.py` reads every file git tracks or would add and refuses private data and names bound in
code. It is the first step of `make pre-ci`. It needs Python 3 and git, nothing else.

| Rule | Catches | Where |
|---|---|---|
| `account` | a run of twelve digits that is not the placeholder `999988887777`, has no hex digit beside it, and does not stand in the tag of an image pinned by digest (between `:` and `@sha256:`, where a build timestamp stands) | every file |
| `home-path` | `/Users/<name>` or `/home/<name>` | every file |
| `cell-name` | a name in the form of a Cell of the Cell model, `<bau\|exp\|prod>-<region>-<nn>` (the rule of `infra/cell/no_name_literals_test.py`) | every file outside `docs/` |
| `factory-name` | the word `pilot`, the first Factory of the Cell model, also in `m1-pilot` | every file outside `docs/` |
| `repo-name` | the word `sfa`, the short name of the Factory repository | every file outside `docs/` |
| `unreadable` | a file that is not UTF-8 text, or a symbolic link | every file |
| `testing-doc` | `.github/workflows/` parseable jobs, every CI job / non-excluded `Makefile` target / `*.tftest.hcl` / `probe-runs.md` citation in `docs/testing.md` (refusing unknown `make <target>` entries in `Command`), and every tracked Python test file outside `tools/guard/` wired into `Makefile`'s `pre-ci` recipe | `.github/workflows/`, `Makefile`, `docs/testing.md`, tracked tests |

Not read: `tools/guard/` itself (its tests plant one fault per rule).

## The baseline

`baseline.json` holds the count of accepted hits per text-scan rule and file (`testing-doc` findings are always errors and are not tracked in `baseline.json`). It is empty: no accepted hit is left.

A count above the baseline, or a hit in a file the baseline does not name, fails with exit 1 and prints file, line and
rule. A count below the baseline fails too, until `python3 tools/guard/guard.py --update` lowers it; `--update`
never raises a count and never adds a file. So the baseline only shrinks.

A file with baseline hits that is renamed is a new file to the guard. Remove the hits in the same change. If that is
not possible, move its entry in `baseline.json` by hand and say so in the pull request; the reviewer checks that the
total per rule did not grow.

## Exit codes

0: every count equals the baseline. 1: a finding or a stale baseline. 2: the guard could not read its input (git
failed, the baseline is missing or is not a map of rule to file to count).

## What it cannot catch

A name of a person (there is no list of names; the review reads for them). A secret (no pattern is tried; a secret never
belongs in a file, see `AGENTS.md`). An account number written with separators. A new name of an installation, Factory
or Stream that is not one of the three above: the rule that every name comes from an input file is checked in review and
by the render of a second example.
