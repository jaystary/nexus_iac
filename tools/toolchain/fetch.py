#!/usr/bin/env python3
"""Fetch the tools of versions.json into a cache outside the checkout, each checked against its published sha256.

Usage: fetch.py          fetch what is missing, check what is there; exit 1 names the first failure
       fetch.py --dir    print the toolchain directory (bin/ for PATH, python/ for PYTHONPATH); fetches nothing

The cache is $NEXUS_IAC_CACHE, else $HOME/.cache/nexus_iac. A download is kept and checked again on every run. A new
toolchain directory is filled beside its place and moved there in one step, so a failed fetch never leaves half a
toolchain on PATH; an existing one must hold every file equal to its member of the checked download, so a changed file
fails and is not repaired. Standard library only.
"""
import hashlib
import io
import json
import os
import pathlib
import platform
import re
import shutil
import sys
import tarfile
import tempfile
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent
VERSIONS = HERE / "versions.json"
CACHE = pathlib.Path(os.environ.get("NEXUS_IAC_CACHE") or pathlib.Path.home() / ".cache" / "nexus_iac")
MACHINES = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}
KEYS = ("name", "version", "released", "source", "checksums", "platforms")
SHA256 = re.compile(r"[0-9a-f]{64}")


class Failed(Exception):
    pass


def toolchain_dir():
    # One directory per content of versions.json, so worktrees on different pins never share a binary.
    return CACHE / f"toolchain-{hashlib.sha256(VERSIONS.read_bytes()).hexdigest()[:12]}"


def this_platform():
    return f"{platform.system().lower()}_{MACHINES.get(platform.machine().lower(), platform.machine().lower())}"


def tools(doc):
    """The tools of versions.json after the checks every pin needs: its keys, https URLs and 64 hex digits."""
    out = doc.get("tools") if isinstance(doc, dict) else None
    if not isinstance(out, list) or not out:
        raise Failed("versions.json: tools must be a non-empty list")
    for tool in out:
        missing = [k for k in KEYS if k not in tool]
        if missing:
            raise Failed(f"versions.json: {tool.get('name', '?')} lacks {', '.join(missing)}")
        for plat, entry in tool["platforms"].items():
            if not str(entry.get("url", "")).startswith("https://"):
                raise Failed(f"versions.json: {tool['name']} {plat}: url must be https://")
            if not SHA256.fullmatch(str(entry.get("sha256", ""))):
                raise Failed(f"versions.json: {tool['name']} {plat}: sha256 must be 64 lowercase hex digits")
    return out


def replace(path, data, mode):
    """Write data to path through a temporary file beside it, so a parallel run never reads half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        pathlib.Path(tmp).unlink(missing_ok=True)
        raise


def download(tool, plat, entry):
    """The bytes of the release file, from the cache or the URL, after the sha256 check."""
    name = tool["name"]
    # The platform is part of the name: kubectl's file is called kubectl on every platform.
    path = CACHE / "downloads" / f"{name}-{tool['version']}-{plat}-{entry['url'].rsplit('/', 1)[1]}"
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


def member_bytes(name, archive, member):
    data = archive.extractfile(member) if member.isfile() else None
    if data is None:
        raise Failed(f"{name}: archive member {member.name} is not a regular file")
    return data.read()


def members(tool, entry, data):
    """{relative target path: bytes} of what the tool installs."""
    name, member = tool["name"], entry.get("member")
    if member is None:
        return {pathlib.PurePosixPath("bin") / name: data}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        if not member.endswith("/"):
            return {pathlib.PurePosixPath("bin") / name: member_bytes(name, archive, archive.getmember(member))}
        # A Python package: every regular file below the directory member, into python/<last part of the member>.
        package = pathlib.PurePosixPath(member).name
        out = {}
        for m in archive.getmembers():
            if m.name.startswith(member) and not m.isdir():
                rel = pathlib.PurePosixPath(m.name).relative_to(member)
                if rel.is_absolute() or ".." in rel.parts:
                    raise Failed(f"{name}: archive member {m.name} leaves its directory")
                out[pathlib.PurePosixPath("python") / package / rel] = member_bytes(name, archive, m)
        return out


def expected(doc):
    """{relative path: (tool name, bytes)} of the whole toolchain for this platform."""
    plat, out = this_platform(), {}
    for tool in tools(doc):
        entry = tool["platforms"].get(plat) or tool["platforms"].get("any")
        if entry is None:
            raise Failed(f"{tool['name']}: versions.json pins no build for {plat}")
        out.update({rel: (tool["name"], data) for rel, data in members(tool, entry, download(tool, plat, entry)).items()})
    return out


def inside(base, rel):
    """base/rel, refused unless it resolves to a place below base."""
    target = (base / rel).resolve()
    if not target.is_relative_to(base.resolve()):
        raise Failed(f"{rel} resolves outside {base}")
    return target


def install(files, here):
    """Fill a sibling directory and move it to here in one step; a failure removes the sibling."""
    here.parent.mkdir(parents=True, exist_ok=True)
    stage = pathlib.Path(tempfile.mkdtemp(dir=here.parent, prefix=f".{here.name}."))
    try:
        for rel, (_, data) in files.items():
            replace(inside(stage, rel), data, 0o755 if rel.parts[0] == "bin" else 0o644)
        try:
            os.replace(stage, here)
        except OSError:
            if not here.is_dir():
                raise
            # A parallel run moved its own complete directory there first; check() reads it next.
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def check(files, here):
    for rel, (name, data) in files.items():
        target = inside(here, rel)
        if not target.is_file() or target.read_bytes() != data:
            raise Failed(f"{name}: {target} differs from the checked download; remove {here} and run make toolchain again")


def main(argv):
    if argv == ["--dir"]:
        print(toolchain_dir())
        return 0
    if argv:
        print(__doc__, file=sys.stderr)
        return 2
    here = toolchain_dir()
    try:
        files = expected(json.loads(VERSIONS.read_text(encoding="utf-8")))
        if not here.exists():
            install(files, here)
        check(files, here)
    except (Failed, OSError, KeyError, ValueError, tarfile.TarError) as error:
        print(f"toolchain: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
