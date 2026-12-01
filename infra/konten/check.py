#!/usr/bin/env python3
"""Check every account file in infra/konten against konto.schema.json.

    check.py [ACCOUNT_FILE...]       default: every infra/konten/*.yaml; exit 1 on a finding
    check.py --wert ACCOUNT_FILE PATH print one value (PATH like spec.quote.vcpuOnDemand) of a valid file; exit 1 otherwise

Parser, validator and the schema-field rules are the ones of infra/installationen/check.py (standard library only), so both
input levels follow the same convention. --wert lets infra/preflight.sh and the README read a value without a YAML tool.
Capacity limits are evaluated by calling the one capacity rule in infra/cell/kapazitaet (managed groups, NAT instance, and
declared Karpenter pool CPU limits as one sum against spec.kapazitaet.vcpuGesamt).
"""
import datetime
import importlib.util
import json
import math
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
SCHEMA = HERE / "konto.schema.json"
KAPAZITAET_MODULE = HERE.parent / "cell" / "kapazitaet"
GROESSEN = {"XS": "t4g.large"}
_spec = importlib.util.spec_from_file_location("installationen_check", HERE.parent / "installationen" / "check.py")
installationen = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(installationen)


# What infra/konto writes from. An account whose objects another repository owns (kontoObjekte: vorhanden) names none of
# FREMD; it may name cost allocation tags only this repository adds there, with the installation that applies them.
EIGEN = ("kontoweiteInstallation", "quote", "scad", "budgetDeckel", "costAllocationTags")
FREMD = ("kontoweiteInstallation", "scad", "budgetDeckel", "loeschschutzAufgehoben")
TAGS = ("factory", "installation", "stream", "task", "agent", "eksCluster", "eksNamespace", "karpenterNodepool", "installationPvc")


def validate(doc, schema):
    """Account-only date and notification-count checks supplement the shared schema subset."""
    findings = installationen.validate(doc, schema)
    spec = doc.get("spec") if isinstance(doc.get("spec"), dict) else {}
    tags = spec.get("costAllocationTags") if isinstance(spec.get("costAllocationTags"), dict) else {}
    if spec.get("kontoObjekte") == "vorhanden":
        findings += [f"$.spec: {k} is not named with kontoObjekte vorhanden" for k in FREMD if k in spec]
        if ("costAllocationTags" in spec) != ("costAllocationTagsInstallation" in spec):
            findings.append("$.spec: costAllocationTags and costAllocationTagsInstallation go together with kontoObjekte vorhanden")
        elif "costAllocationTags" in spec and not tags:
            findings.append("$.spec.costAllocationTags: empty; leave both keys out instead")
    elif spec.get("kontoObjekte") == "eigen":
        findings += [f"$.spec: {k} missing" for k in EIGEN if k not in spec]
        findings += [f"$.spec.costAllocationTags: {k} missing" for k in TAGS if "costAllocationTags" in spec and k not in tags]
        if "costAllocationTagsInstallation" in spec:
            findings.append("$.spec: costAllocationTagsInstallation is named only with kontoObjekte vorhanden; kontoweiteInstallation applies the tags")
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
    """The account's kontoweiteInstallation is a permanent Cell of infra/installationen beside infra/konten in this account."""
    owner, account = installationen.dig(doc, "spec", "kontoweiteInstallation"), installationen.dig(doc, "metadata", "name")
    if owner is None:
        return [f"{path.name}: kontoweiteInstallation missing; the account needs one owner of its account-wide objects"]
    manifest = path.resolve().parent.parent / "installationen" / f"{owner}.yaml"
    if not manifest.is_file():
        return [f"{path.name}: kontoweiteInstallation names no permanent Cell {owner} of account {account} in infra/installationen"]
    try:
        parsed = installationen.parse_yaml(manifest.read_text(encoding="utf-8"))
    except (OSError, installationen.YamlError) as err:
        return [f"{path.name}: cannot read kontoweiteInstallation {manifest.name}: {err}"]
    spec = installationen.dig(parsed, "spec")
    if not isinstance(spec, dict) or spec.get("account") != account or "wiederaufbauVon" in spec:
        return [f"{path.name}: kontoweiteInstallation names no permanent Cell {owner} of account {account} in infra/installationen"]
    return []


def _find_tofu():
    found = shutil.which("tofu")
    if found:
        return found
    fetch = HERE.parents[1] / "tools" / "toolchain" / "fetch.py"
    if fetch.is_file():
        res = subprocess.run([sys.executable, str(fetch), "--dir"], capture_output=True, text=True, check=False)
        if res.returncode == 0:
            candidate = pathlib.Path(res.stdout.strip()) / "bin" / "tofu"
            if candidate.is_file():
                return str(candidate)
    return None


def _eval_kapazitaet(kap, rechner, pools, pool_vcpu_je_instanz=None):
    """Evaluate infra/cell/kapazitaet (the one capacity rule) offline via tofu console and return its findings."""
    tofu = _find_tofu()
    if not tofu:
        return ["tofu not found in PATH or toolchain cache; run make toolchain"]
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = pathlib.Path(tmp)
        vars_file = tmp_path / "vars.tfvars.json"
        vars_file.write_text(
            json.dumps({
                "kapazitaet": kap,
                "rechner": rechner,
                "pools": pools,
                "pool_vcpu_je_instanz": pool_vcpu_je_instanz or {},
            }),
            encoding="utf-8",
        )
        env = {k: v for k, v in os.environ.items() if not k.startswith(("AWS_", "TF_"))}
        env.update(TF_DATA_DIR=str(tmp_path / "data"), TF_IN_AUTOMATION="1")
        res = subprocess.run(
            [
                tofu,
                f"-chdir={KAPAZITAET_MODULE}",
                "console",
                f"-state={tmp_path / 'empty.tfstate'}",
                f"-var-file={vars_file}",
                "-no-color",
            ],
            input="jsonencode(local.ergebnis)\n",
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
    if res.returncode != 0:
        err = (res.stderr or res.stdout).strip().splitlines()
        return [f"infra/cell/kapazitaet evaluation failed: {' '.join(err[:3])}"]
    try:
        data = json.loads(json.loads(res.stdout.strip()))
        if not isinstance(data, dict) or not isinstance(data.get("passt"), bool) or not isinstance(data.get("befunde"), list):
            raise ValueError("unexpected kapazitaet output")
    except (ValueError, json.JSONDecodeError) as err:
        return [f"infra/cell/kapazitaet returned unreadable output: {err}"]
    if data["passt"]:
        return []
    return [str(b) for b in data["befunde"]] or ["spec.kapazitaet check failed"]


def _manifest_compute(inst):
    """Extract (rechner, pools, errors) matching infra/cell/main.tf, eks.tf, steuerung.tf and netz.tf."""
    spec = inst.get("spec") if isinstance(inst.get("spec"), dict) else {}
    errors = []
    groesse = spec.get("groesse")
    system_type = GROESSEN.get(groesse)
    if not system_type:
        errors.append(f"unsupported spec.groesse {groesse!r}")
    system_count = spec["systemKnoten"] if "systemKnoten" in spec else 2
    if not (isinstance(system_count, int) and not isinstance(system_count, bool) and system_count >= 0):
        errors.append(f"invalid spec.systemKnoten {system_count!r}")
    knoten_raw = spec.get("knoten")
    if knoten_raw is not None and not isinstance(knoten_raw, dict):
        errors.append("spec.knoten must be a mapping")
        knoten = {}
    else:
        knoten = knoten_raw or {}
    if "steuerung" in knoten and not isinstance(knoten["steuerung"], dict):
        errors.append("spec.knoten.steuerung must be a mapping")
        steuerung = {}
    else:
        steuerung = knoten.get("steuerung") or {}
    steuer_type = steuerung.get("typ", "t4g.medium")
    steuer_min = steuerung["min"] if "min" in steuerung else 1
    steuer_max = steuerung["max"] if "max" in steuerung else steuer_min
    if not (isinstance(steuer_type, str) and steuer_type):
        errors.append(f"invalid spec.knoten.steuerung.typ {steuer_type!r}")
    if not (isinstance(steuer_max, int) and not isinstance(steuer_max, bool) and steuer_max >= 0):
        errors.append(f"invalid spec.knoten.steuerung.max {steuer_max!r}")
    nat_type = spec["natTyp"] if "natTyp" in spec else "t4g.nano"
    if not (isinstance(nat_type, str) and nat_type):
        errors.append(f"invalid spec.natTyp {nat_type!r}")
    rechner = [] if errors else [
        {"typen": [system_type], "anzahl": system_count},
        {"typen": [steuer_type], "anzahl": steuer_max},
        {"typen": [nat_type], "anzahl": 1},
    ]
    pools = {}
    for pool_name, pool_cfg in sorted(knoten.items()):
        if not (isinstance(pool_cfg, dict) and "limits" in pool_cfg):
            continue
        limits = pool_cfg.get("limits")
        raw = limits.get("cpu") if isinstance(limits, dict) else None
        if isinstance(raw, bool) or raw is None or not isinstance(raw, (int, float, str)):
            pools[pool_name] = ""
        elif isinstance(raw, float) and not math.isfinite(raw):
            pools[pool_name] = ""
        else:
            pools[pool_name] = str(raw)
    pool_vcpu_je_instanz = {}
    normen_gov = installationen.dig(inst, "spec", "components", "normen", "governance")
    if isinstance(normen_gov, dict) and normen_gov.get("enabled") is True and normen_gov.get("proverTools") is not None:
        pools["normen-prover-amd64"] = "4"
        pool_vcpu_je_instanz["normen-prover-amd64"] = 4
    return rechner, pools, pool_vcpu_je_instanz, errors


def _is_metal_size(size):
    return size == "metal" or size.startswith("metal-")


def capacity_findings(path, doc):
    """Check managed compute + Karpenter pool limits via infra/cell/kapazitaet and validate sandboxed instance families."""
    inst_dir = path.resolve().parent.parent / "installationen"
    if not inst_dir.is_dir():
        return []
    account = installationen.dig(doc, "metadata", "name")
    kap = installationen.dig(doc, "spec", "kapazitaet") or {}
    vcpu_total = kap.get("vcpuGesamt")
    vcpu_per_inst = kap.get("vcpuJeInstanz")
    vcpu_map = kap.get("vcpu") or {}
    out = []
    for manifest in sorted(inst_dir.glob("*.yaml")):
        try:
            inst = installationen.parse_yaml(manifest.read_text(encoding="utf-8"))
        except (OSError, installationen.YamlError) as err:
            out.append(f"{path.name}: cannot read {manifest.name} for capacity check: {err}")
            continue
        if installationen.dig(inst, "spec", "account") != account:
            continue
        rechner, pools, pool_vcpu_je_instanz, comp_errors = _manifest_compute(inst)
        if comp_errors:
            out += [f"{path.name}: {manifest.name} {err}" for err in comp_errors]
        else:
            out += [
                f"{path.name}: {manifest.name} {finding}"
                for finding in _eval_kapazitaet(kap, rechner, pools, pool_vcpu_je_instanz)
            ]
        knoten = installationen.dig(inst, "spec", "knoten")
        if isinstance(knoten, dict) and "sandboxed" in knoten:
            nested, supported, fam_findings = installationen.sandboxed_family_check(
                f"{path.name}: {manifest.name} ", knoten["sandboxed"], strict_types=True,
            )
            out += fam_findings
            if nested is None:
                continue
            kind = "nested-virtualization (non-.metal)" if nested else "bare-metal (.metal)"
            for family in supported:
                matches = []
                for itype, vcpu in vcpu_map.items():
                    if not (isinstance(itype, str) and itype.startswith(f"{family}.")):
                        continue
                    size = itype.split(".", 1)[1]
                    if not re.fullmatch(r"[a-z0-9-]+", size):
                        continue
                    if not (isinstance(vcpu, int) and not isinstance(vcpu, bool) and vcpu <= vcpu_per_inst and vcpu <= vcpu_total):
                        continue
                    if (not _is_metal_size(size)) if nested else _is_metal_size(size):
                        matches.append(itype)
                if not matches:
                    out.append(f"{path.name}: {manifest.name} spec.knoten.sandboxed.instanceFamilies includes {family!r}, "
                               f"but spec.kapazitaet.vcpu allows no {kind} {family}.* type within vcpuJeInstanz ({vcpu_per_inst}) "
                               f"and vcpuGesamt ({vcpu_total})")
    return out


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
        # The owner and installations sit beside infra/konten; a fixture elsewhere (infra/konto/tests) has no infra/installationen beside it.
        beside = doc is not None and not found and path.resolve().parent.name == "konten"
        owned = beside and installationen.dig(doc, "spec", "kontoObjekte") != "vorhanden"
        findings += found + (owner_findings(path, doc) if owned else []) + (capacity_findings(path, doc) if beside else [])
    for line in findings:
        print(line, file=sys.stderr)
    print(f"konten: {len(paths)} account file(s), {len(findings)} finding(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
