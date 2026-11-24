#!/usr/bin/env python3
"""Check every account file in infra/konten against konto.schema.json (Spec 55 P3).

    check.py [ACCOUNT_FILE...]       default: every infra/konten/*.yaml; exit 1 on a finding
    check.py --wert ACCOUNT_FILE PATH print one value (PATH like spec.quote.vcpuOnDemand) of a valid file; exit 1 otherwise

Parser, validator and the schema-field rules are the ones of infra/zellen/check.py (standard library only), so both
input levels follow the same convention. --wert lets infra/preflight.sh and the README read a value without a YAML tool.
"""
import datetime
import importlib.util
import json
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
SCHEMA = HERE / "konto.schema.json"
_spec = importlib.util.spec_from_file_location("zellen_check", HERE.parent / "zellen" / "check.py")
zellen = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(zellen)


def validate(doc, schema):
    """Account-only date and notification-count checks supplement the shared schema subset."""
    findings = zellen.validate(doc, schema)
    for key in ("kursdatum", "periodeAb"):
        value = zellen.dig(doc, "spec", "budgetDeckel", key)
        if isinstance(value, str):
            try:
                datetime.date.fromisoformat(value)
            except ValueError:
                findings.append(f"$.spec.budgetDeckel.{key}: invalid date")
    thresholds = zellen.dig(doc, "spec", "budgetDeckel", "schwellenProzent")
    if isinstance(thresholds, list) and len(thresholds) > 5:
        findings.append("$.spec.budgetDeckel.schwellenProzent: more than 5 items")
    return findings


def file_findings(path, schema):
    """Findings of one account file and the parsed document (None if unreadable)."""
    try:
        doc = zellen.parse_yaml(path.read_text(encoding="utf-8"))
    except (OSError, zellen.YamlError) as err:
        return [f"{path.name}: {err}"], None
    out = [f"{path.name}: {f}" for f in validate(doc, schema)]
    if zellen.dig(doc, "metadata", "name") != path.stem:
        out.append(f"{path.name}: metadata.name {zellen.dig(doc, 'metadata', 'name')!r} must equal the file name")
    return out, doc


def owner_findings(path, doc):
    """The account's kontoweiteCell is a permanent Cell of infra/zellen beside infra/konten in this account (spec 11)."""
    owner, account = zellen.dig(doc, "spec", "kontoweiteCell"), zellen.dig(doc, "metadata", "name")
    if owner is None:
        return [f"{path.name}: kontoweiteCell missing; the account needs one owner of its account-wide objects"]
    manifest = path.parent.parent / "zellen" / f"{owner}.yaml"
    spec = zellen.parse_yaml(manifest.read_text(encoding="utf-8")).get("spec", {}) if manifest.is_file() else {}
    if spec.get("account") != account or "wiederaufbauVon" in spec:
        return [f"{path.name}: kontoweiteCell names no permanent Cell {owner} of account {account} in infra/zellen"]
    # Review k7: once the account has the Cell whose states and inputs predate E23.321, it stays the owner; an edit of this
    # file never makes it a Cell with an end (spec 11, "Abbau einer Cell").
    marked = []
    for other in sorted(manifest.parent.glob("*.yaml")):
        other_spec = zellen.parse_yaml(other.read_text(encoding="utf-8")).get("spec", {})
        if other.stem != owner and other_spec.get("account") == account and zellen.erste(other_spec):
            marked.append(other.stem)
    if marked and not zellen.erste(spec):
        return [f"{path.name}: kontoweiteCell {owner} carries neither namen.stateOhneWorkspace nor namen.eingabeOhneCell, which "
                f"{marked[0]} of this account carries; it stays the owner"]
    return []


def main(argv):
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    if argv[:1] == ["--wert"]:
        if len(argv) != 3:
            print("usage: check.py --wert ACCOUNT_FILE PATH", file=sys.stderr)
            return 2
        findings, doc = file_findings(pathlib.Path(argv[1]), schema)
        value = zellen.dig(doc, *argv[2].split("."))
        if findings or value is None or isinstance(value, (dict, list)):
            print("\n".join(findings) or f"{argv[2]}: no single value", file=sys.stderr)
            return 1
        print(json.dumps(value) if isinstance(value, bool) else value)
        return 0
    paths = [pathlib.Path(a) for a in argv] or sorted(HERE.glob("*.yaml"))
    findings = zellen.schema_findings(schema)
    for path in paths:
        found, doc = file_findings(path, schema)
        # The owner is a Cell beside infra/konten; a fixture elsewhere (infra/konto/tests) has no infra/zellen beside it.
        owned = doc is not None and not found and path.resolve().parent.name == "konten"
        findings += found + (owner_findings(path, doc) if owned else [])
    for line in findings:
        print(line, file=sys.stderr)
    print(f"konten: {len(paths)} account file(s), {len(findings)} finding(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
