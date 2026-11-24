#!/usr/bin/env python3
"""Check every account file in infra/konten against konto.schema.json (Spec 55 P3).

    check.py [ACCOUNT_FILE...]       default: every infra/konten/*.yaml; exit 1 on a finding
    check.py --wert ACCOUNT_FILE PATH print one value (PATH like spec.quote.vcpuOnDemand) of a valid file; exit 1 otherwise

Parser, validator and the schema-field rules are the ones of infra/installationen/check.py (standard library only), so both
input levels follow the same convention. --wert lets infra/preflight.sh and the README read a value without a YAML tool.
"""
import datetime
import importlib.util
import json
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
SCHEMA = HERE / "konto.schema.json"
_spec = importlib.util.spec_from_file_location("installationen_check", HERE.parent / "installationen" / "check.py")
installationen = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(installationen)


# What infra/konto and ledger/aws write from; an account whose objects another repository owns (kontoObjekte: vorhanden)
# names none of them, so nothing here can plan a change to them.
EIGEN = ("kontoweiteInstallation", "quote", "scad", "budgetDeckel", "costAllocationTags")
FREMD = ("kontoweiteInstallation", "scad", "budgetDeckel", "costAllocationTags", "loeschschutzAufgehoben")


def validate(doc, schema):
    """Account-only date and notification-count checks supplement the shared schema subset."""
    findings = installationen.validate(doc, schema)
    spec = doc.get("spec") if isinstance(doc.get("spec"), dict) else {}
    if spec.get("kontoObjekte") == "vorhanden":
        findings += [f"$.spec: {k} is not named with kontoObjekte vorhanden" for k in FREMD if k in spec]
    elif spec.get("kontoObjekte") == "eigen":
        findings += [f"$.spec: {k} missing" for k in EIGEN if k not in spec]
    for key in ("kursdatum", "periodeAb"):
        value = installationen.dig(doc, "spec", "budgetDeckel", key)
        if isinstance(value, str):
            try:
                datetime.date.fromisoformat(value)
            except ValueError:
                findings.append(f"$.spec.budgetDeckel.{key}: invalid date")
    thresholds = installationen.dig(doc, "spec", "budgetDeckel", "schwellenProzent")
    if isinstance(thresholds, list) and len(thresholds) > 5:
        findings.append("$.spec.budgetDeckel.schwellenProzent: more than 5 items")
    return findings


def file_findings(path, schema):
    """Findings of one account file and the parsed document (None if unreadable)."""
    try:
        doc = installationen.parse_yaml(path.read_text(encoding="utf-8"))
    except (OSError, installationen.YamlError) as err:
        return [f"{path.name}: {err}"], None
    out = [f"{path.name}: {f}" for f in validate(doc, schema)]
    if installationen.dig(doc, "metadata", "name") != path.stem:
        out.append(f"{path.name}: metadata.name {installationen.dig(doc, 'metadata', 'name')!r} must equal the file name")
    return out, doc


def owner_findings(path, doc):
    """The account's kontoweiteInstallation is a permanent Cell of infra/installationen beside infra/konten in this account (spec 11)."""
    owner, account = installationen.dig(doc, "spec", "kontoweiteInstallation"), installationen.dig(doc, "metadata", "name")
    if owner is None:
        return [f"{path.name}: kontoweiteInstallation missing; the account needs one owner of its account-wide objects"]
    manifest = path.parent.parent / "installationen" / f"{owner}.yaml"
    spec = installationen.parse_yaml(manifest.read_text(encoding="utf-8")).get("spec", {}) if manifest.is_file() else {}
    if spec.get("account") != account or "wiederaufbauVon" in spec:
        return [f"{path.name}: kontoweiteInstallation names no permanent Cell {owner} of account {account} in infra/installationen"]
    return []


def main(argv):
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    if argv[:1] == ["--wert"]:
        if len(argv) != 3:
            print("usage: check.py --wert ACCOUNT_FILE PATH", file=sys.stderr)
            return 2
        findings, doc = file_findings(pathlib.Path(argv[1]), schema)
        value = installationen.dig(doc, *argv[2].split("."))
        if findings or value is None or isinstance(value, (dict, list)):
            print("\n".join(findings) or f"{argv[2]}: no single value", file=sys.stderr)
            return 1
        print(json.dumps(value) if isinstance(value, bool) else value)
        return 0
    paths = [pathlib.Path(a) for a in argv] or sorted(HERE.glob("*.yaml"))
    findings = installationen.schema_findings(schema)
    for path in paths:
        found, doc = file_findings(path, schema)
        # The owner is a Cell beside infra/konten; a fixture elsewhere (infra/konto/tests) has no infra/installationen beside it.
        owned = (doc is not None and not found and path.resolve().parent.name == "konten"
                 and installationen.dig(doc, "spec", "kontoObjekte") != "vorhanden")
        findings += found + (owner_findings(path, doc) if owned else [])
    for line in findings:
        print(line, file=sys.stderr)
    print(f"konten: {len(paths)} account file(s), {len(findings)} finding(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
