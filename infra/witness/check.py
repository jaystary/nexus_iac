#!/usr/bin/env python3
"""Validate off-host witness manifests (infra/witness/eingabe/*.yaml) against infra/witness/witness.schema.json.

    python3 infra/witness/check.py [MANIFEST...]

Default: every infra/witness/eingabe/*.yaml (including local gitignored witness manifests). Enforces JSON Schema via
the toolchain-pinned `jv` binary plus filename parity (metadata.name == file stem) and D17/OD-NS-05 cross-field checks.
"""

import json
import pathlib
import shutil
import subprocess
import sys
import tempfile

import yaml

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SCHEMA = HERE / "witness.schema.json"
EINGABE = HERE / "eingabe"


def _jv_bin():
    toolchain = subprocess.run(
        [sys.executable, str(ROOT / "tools/toolchain/fetch.py"), "--dir"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    pinned = pathlib.Path(toolchain) / "bin" / "jv"
    if pinned.is_file():
        return str(pinned)
    found = shutil.which("jv")
    if found:
        return found
    raise RuntimeError(f"jv not found at {pinned} or on PATH")


def witness_findings(paths, schema_path=SCHEMA):
    jv = _jv_bin()
    out = []
    with tempfile.TemporaryDirectory() as tmp:
        for idx, path in enumerate(paths):
            try:
                doc = yaml.safe_load(path.read_text(encoding="utf-8"))
            except (OSError, yaml.YAMLError) as err:
                out.append(f"{path.name}: failed to parse YAML: {err}")
                continue
            if not isinstance(doc, dict):
                out.append(f"{path.name}: witness manifest must be a YAML mapping")
                continue
            json_path = pathlib.Path(tmp) / f"manifest-{idx}.json"
            json_path.write_text(json.dumps(doc), encoding="utf-8")
            res = subprocess.run([jv, str(schema_path), str(json_path)], capture_output=True, text=True)
            if res.returncode != 0:
                msg = [line.strip() for line in (res.stderr or res.stdout).splitlines() if line.strip()]
                out.append(f"{path.name}: schema validation failed: {'; '.join(msg[:8])}")
            meta_name = (doc.get("metadata") or {}).get("name") if isinstance(doc.get("metadata"), dict) else None
            if meta_name != path.stem:
                out.append(f"{path.name}: metadata.name {meta_name!r} must equal filename stem {path.stem!r}")
            spec = doc.get("spec") if isinstance(doc.get("spec"), dict) else {}
            if spec.get("witnessedInstallation") == meta_name:
                out.append(f"{path.name}: D17: metadata.name must differ from spec.witnessedInstallation")
            w_acct = spec.get("witnessAccountId")
            wd_acct = spec.get("witnessedAccountId")
            typ = spec.get("typ")
            allow_same = spec.get("allowSameAccountNonProd", False)
            if isinstance(w_acct, str) and isinstance(wd_acct, str) and w_acct == wd_acct:
                if not (typ != "prod" and allow_same is True):
                    out.append(f"{path.name}: D17: spec.witnessAccountId must be disjoint from spec.witnessedAccountId")
    return out


def main(argv):
    paths = [pathlib.Path(a) for a in argv] or sorted(EINGABE.glob("*.yaml"))
    if not paths:
        print("witness: 0 manifest(s) found", file=sys.stderr)
        return 1
    findings = witness_findings(paths)
    for line in findings:
        print(line, file=sys.stderr)
    print(f"witness: {len(paths)} manifest(s), {len(findings)} finding(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
