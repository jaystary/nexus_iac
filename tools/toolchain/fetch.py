#!/usr/bin/env python3
"""Fetch the tools of versions.json into a cache outside the checkout, each checked against its published sha256.

Usage: fetch.py          fetch what is missing, check what is there; exit 1 names every tool that fails
       fetch.py --dir    print the toolchain directory (bin/ for PATH, python/ for PYTHONPATH); fetches nothing

The cache is $NEXUS_IAC_CACHE, else $HOME/.cache/nexus_iac. A download is kept and checked again on every run; an
installed file must equal its member of the checked download byte for byte, so a changed file fails and is not repaired.
Standard library only.
"""
import hashlib
import io
import json
import os
import pathlib
import platform
import sys
import tarfile
import tempfile
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent
VERSIONS = HERE / "versions.json"
CACHE = pathlib.Path(os.environ.get("NEXUS_IAC_CACHE") or pathlib.Path.home() / ".cache" / "nexus_iac")
MACHINES = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}


class Failed(Exception):
    pass


def toolchain_dir():
    # One directory per content of versions.json, so worktrees on different pins never share a binary.
    return CACHE / f"toolchain-{hashlib.sha256(VERSIONS.read_bytes()).hexdigest()[:12]}"


def this_platform():
    return f"{platform.system().lower()}_{MACHINES.get(platform.machine().lower(), platform.machine().lower())}"


def replace(path, data, mode):
    """Write data to path through a temporary file beside it, so a parallel run never reads half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    with os.fdopen(fd, "wb") as out:
        out.write(data)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def download(tool, entry):
    """The bytes of the release file, from the cache or the URL, after the sha256 check."""
    name = tool["name"]
    path = CACHE / "downloads" / f"{name}-{tool['version']}-{entry['url'].rsplit('/', 1)[1]}"
    cached = path.is_file()
    if cached:
        data = path.read_bytes()
    else:
        with urllib.request.urlopen(entry["url"], timeout=300) as answer:
            data = answer.read()
    digest = hashlib.sha256(data).hexdigest()
    if digest != entry["sha256"]:
        raise Failed(f"{name}: {path if cached else entry['url']} has sha256 {digest}, versions.json pins {entry['sha256']}")
    if not cached:
        replace(path, data, 0o644)
    return data


def members(tool, entry, data):
    """{relative target path: bytes} of what the tool installs."""
    member = entry.get("member")
    if member is None:
        return {pathlib.Path("bin") / tool["name"]: data}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        if not member.endswith("/"):
            return {pathlib.Path("bin") / tool["name"]: archive.extractfile(member).read()}
        # A Python package: every regular file below the directory member, into python/<last part of the member>.
        package = pathlib.PurePosixPath(member).name
        return {pathlib.Path("python") / package / pathlib.PurePosixPath(m.name).relative_to(member): archive.extractfile(m).read()
                for m in archive.getmembers() if m.isfile() and m.name.startswith(member)}


def install(tool, here):
    entry = tool["platforms"].get(this_platform()) or tool["platforms"].get("any")
    if entry is None:
        raise Failed(f"{tool['name']}: versions.json pins no build for {this_platform()}")
    for rel, data in members(tool, entry, download(tool, entry)).items():
        target = here / rel
        if not target.exists():
            replace(target, data, 0o755 if rel.parts[0] == "bin" else 0o644)
        elif target.read_bytes() != data:
            raise Failed(f"{tool['name']}: {target} differs from the checked download; remove {here} and run make toolchain again")


def main(argv):
    if argv == ["--dir"]:
        print(toolchain_dir())
        return 0
    if argv:
        print(__doc__, file=sys.stderr)
        return 2
    here, failed = toolchain_dir(), []
    for tool in json.loads(VERSIONS.read_text(encoding="utf-8"))["tools"]:
        try:
            install(tool, here)
        except (Failed, OSError, KeyError, tarfile.TarError) as error:
            failed.append(f"toolchain: {error}" if isinstance(error, Failed) else f"toolchain: {tool['name']}: {error}")
    for line in failed:
        print(line, file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
