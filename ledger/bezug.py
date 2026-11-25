"""stream_bezug: the board item each Stream named per UTC hour, from the declaration repository's history.

The workspace layer's SPEC.md 9.3: the first-parent commits of the default branch that change streams/<name>.yaml or
installation.yaml decide; a commit counts from the hour after the one containing its committer time, so the last such
commit before an hour boundary decides that hour. The board repository is installation.board.repo of installation.yaml at
the same commit, else the owner/name of its git.declarationRepo. A Stream file without boardItem, or a removed one, names
no item: its Stream-keyed lines are unreferenced in kosten_bezug_tag. A commit that cannot be read (an invalid boardItem,
a missing or broken installation.yaml) names no item for any Stream and is logged with its id: history is immutable, so
raising would stop every later run. Reads a local clone only; needs git and PyYAML.
"""

from datetime import datetime, timezone
import re
import subprocess
import sys

import yaml

STREAM_FILE = re.compile(r"streams/([a-z][a-z0-9-]{0,34})\.yaml")
REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout


def board_repo(installation):
    spec = installation["installation"]
    repo = (spec.get("board") or {}).get("repo")
    if repo is None:
        # The layer's default: the declaration repository's own owner/name, from the last two parts of its URL.
        repo = "/".join(spec["git"]["declarationRepo"].rstrip("/").removesuffix(".git").split("/")[-2:])
    if not isinstance(repo, str) or not REPO.fullmatch(repo):
        raise ValueError("installation.yaml names no board repository owner/name")
    return repo


def state(repo, commit):
    """{stream: (board repository, item) or None} at a commit."""
    files = [STREAM_FILE.fullmatch(p) for p in git(repo, "ls-tree", "--name-only", commit, "streams/").split()]
    if not any(files):
        return {}
    board = board_repo(yaml.safe_load(git(repo, "show", f"{commit}:installation.yaml")))
    result = {}
    for match in filter(None, files):
        item = (yaml.safe_load(git(repo, "show", f"{commit}:{match[0]}")) or {}).get("stream", {}).get("boardItem")
        if item is not None and (isinstance(item, bool) or not isinstance(item, int) or item < 1):
            raise ValueError(f"{match[0]} at {commit}: boardItem is not an integer of at least 1")
        result[match[1]] = None if item is None else (board, item)
    return result


def hour(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%d %H:00:00")


def stream_bezug(repo, ref="HEAD"):
    """Rows (stream, board_repo, board_item, valid_from, valid_to) of the dbt variable stream_bezug; valid_to None is open."""
    commits = git(repo, "log", "--first-parent", "--reverse", "--format=%H %ct", ref, "--", "streams", "installation.yaml")
    by_hour = {}
    for line in commits.splitlines():
        commit, seconds = line.split()
        # The hour after the one containing the commit; a later commit in the same hour replaces an earlier one.
        try:
            streams = state(repo, commit)
        except (ValueError, KeyError, TypeError, AttributeError, yaml.YAMLError, subprocess.CalledProcessError) as err:
            print(f"stream_bezug: commit {commit} unreadable, its Streams are unreferenced: {err}", file=sys.stderr)
            streams = {}
        by_hour[hour((int(seconds) // 3600 + 1) * 3600)] = streams
    rows, current = [], {}
    for at, streams in sorted(by_hour.items()):
        for name in sorted(set(current) | set(streams)):
            value = streams.get(name)
            if name in current and current[name][1] == value:
                continue
            if name in current:
                current.pop(name)[0]["valid_to"] = at
            if value is not None:
                row = {"stream": name, "board_repo": value[0], "board_item": value[1], "valid_from": at, "valid_to": None}
                rows.append(row)
                current[name] = (row, value)
    return rows
