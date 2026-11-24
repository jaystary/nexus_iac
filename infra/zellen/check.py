#!/usr/bin/env python3
"""Check every Cell manifest in infra/zellen against cell.schema.json (Spec 55 P1, AK-55 Schema-Konvention).

    check.py [MANIFEST...]     default: every infra/zellen/*.yaml; exit 1 on a finding
    check.py --ende CELL [IDENTITY_JSON]
                               print the end date of a throw-away Cell (spec 11, "Abbau einer Cell"), exit 2 for every other
                               Cell; IDENTITY_JSON (tofu output -json cell_identity of infra/cell) must carry the same date

Also checks the schema itself: every field carries description, an allowed-value keyword, default or required
(or x-optional), and x-wirkung with kosten, riskClass and aenderbar. The preconditions in infra/cell/identity.tf
stay the second lock; this is the first, before any plan. Standard library only (the build image has no
jsonschema); check_test.py compares the verdicts with the real jsonschema where it is installed.
"""
import datetime
import json
import pathlib
import re
import sys

HERE = pathlib.Path(__file__).resolve().parent
SCHEMA = HERE / "cell.schema.json"
NAMEN = HERE / "namen.json"
AENDERBAR = ("jederzeit", "mit-neuaufbau", "nie")
# shortcut: a throw-away Cell is rolled out at most 14 days before its end (Vorschlag), until the owner sets the longest proof run.
ENDE_TAGE = 14
WERTE = ("enum", "const", "pattern", "minimum", "maximum", "exclusiveMinimum", "format")
FIXED_SERVICE_REPOSITORIES = frozenset({
    "zentrale-bootstrap", "spire-bootstrap", "factory-operator", "scad-observer",
    "agent-api", "pi", "agent-controller", "token-broker", "hookd",
    "risk-classifier", "gate-service", "referenz-api",
    "lease-service", "hold-queue", "judge-service", "digest-generator",
    "mock-factory", "fuseki", "context-store", "forge-bridge",
    "management-plane", "dokument-leser",
    "ci-bridge", "blaupause", "openshell-supervisor",
    "bau-leicht", "bau-schwer", "bau-container", "ledger",
})


class YamlError(Exception):
    pass


def scalar(text, n):
    text = text.strip()
    if text.startswith('"'):
        m = re.fullmatch(r'("(?:[^"\\]|\\.)*")\s*(#.*)?', text)
        if not m:
            raise YamlError(f"line {n}: bad quoted string")
        return json.loads(m.group(1))
    text = re.split(r"\s#", text, maxsplit=1)[0].strip()
    if text[:1] in "{[|>&*!'%@`" or not text or re.search(r":\s", text):
        raise YamlError(f"line {n}: unsupported value {text!r}")
    if text in ("true", "false"):
        return text == "true"
    if text == "null":
        return None
    if re.fullmatch(r"-?[0-9]+", text):
        return int(text)
    if re.fullmatch(r"-?[0-9]+\.[0-9]+", text):
        return float(text)
    return text


# shortcut: reads only what infra/zellen manifests and the account files use (nested maps, lists of scalars or maps, plain and double-quoted
# scalars, whole-line and trailing comments); anything else is a YamlError, never skipped. Replace with PyYAML if a
# manifest needs more.
def parse_yaml(text):
    rows = []
    for n, raw in enumerate(text.splitlines(), 1):
        if "\t" in raw:
            raise YamlError(f"line {n}: tab character")
        if raw.strip() and not raw.lstrip().startswith("#"):
            rows.append((n, len(raw) - len(raw.lstrip()), raw.strip()))

    def block(i, indent):
        n, ind, body = rows[i]
        if ind != indent:
            raise YamlError(f"line {n}: unexpected indentation")
        if body.startswith("- "):
            out = []
            while i < len(rows) and rows[i][1] == indent and rows[i][2].startswith("- "):
                n, _, body = rows[i]
                if re.fullmatch(r"[A-Za-z][A-Za-z0-9]*:(\s.*)?", body[2:]):
                    # A map as list item: its first key sits after the dash, the others two columns further in.
                    rows[i] = (n, indent + 2, body[2:])
                    item, i = block(i, indent + 2)
                    out.append(item)
                else:
                    out.append(scalar(body[2:], n))
                    i += 1
            return out, i
        out = {}
        while i < len(rows) and rows[i][1] == indent:
            n, _, body = rows[i]
            m = re.fullmatch(r"([A-Za-z][A-Za-z0-9]*):(?:\s+(.*))?", body)
            if not m or body.startswith("- "):
                raise YamlError(f"line {n}: not 'key: value'")
            if m[1] in out:
                raise YamlError(f"line {n}: key {m[1]} twice")
            i += 1
            if m[2] and not m[2].startswith("#"):
                out[m[1]] = scalar(m[2], n)
            elif i < len(rows) and rows[i][1] > indent:
                out[m[1]], i = block(i, rows[i][1])
            else:
                raise YamlError(f"line {n}: {m[1]} has no value")
        if i < len(rows) and rows[i][1] > indent:
            raise YamlError(f"line {rows[i][0]}: unexpected indentation")
        return out, i

    if not rows:
        raise YamlError("empty document")
    doc, _ = block(0, rows[0][1])
    return doc


TYPES = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "boolean": lambda v: isinstance(v, bool),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
}


def validate(value, schema, path="$"):
    """Violations of the JSON Schema keywords cell.schema.json uses; the path names the field."""
    if "type" in schema and not TYPES[schema["type"]](value):
        return [f"{path}: not {schema['type']}"]
    out = []
    if "const" in schema and value != schema["const"]:
        out.append(f"{path}: {value!r} is not {schema['const']!r}")
    if "enum" in schema and value not in schema["enum"]:
        out.append(f"{path}: {value!r} not in {schema['enum']}")
    if isinstance(value, str):
        if "pattern" in schema and not re.search(schema["pattern"], value):
            out.append(f"{path}: {value!r} does not match {schema['pattern']}")
        if len(value) > schema.get("maxLength", len(value)):
            out.append(f"{path}: longer than {schema['maxLength']}")
    if TYPES["number"](value):
        if value < schema.get("minimum", value):
            out.append(f"{path}: {value} below {schema['minimum']}")
        if value > schema.get("maximum", value):
            out.append(f"{path}: {value} above {schema['maximum']}")
        if "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
            out.append(f"{path}: {value} not above {schema['exclusiveMinimum']}")
    if isinstance(value, dict):
        out += [f"{path}: {k} missing" for k in schema.get("required", []) if k not in value]
        props = schema.get("properties", {})
        for k, v in value.items():
            if k in props:
                out += validate(v, props[k], f"{path}.{k}")
            elif schema.get("additionalProperties") is False:
                out.append(f"{path}: unknown field {k}")
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            out.append(f"{path}: fewer than {schema['minItems']} items")
        if schema.get("uniqueItems") and len(set(map(json.dumps, value))) != len(value):
            out.append(f"{path}: duplicate items")
        for i, v in enumerate(value):
            out += validate(v, schema.get("items", {}), f"{path}[{i}]")
    return out


def schema_findings(schema, path="$"):
    """Spec 55 section 4 point 2: the parts every field carries."""
    out = []
    for name, f in schema.get("properties", {}).items():
        p = f"{path}.{name}"
        if not f.get("description"):
            out.append(f"{p}: description missing")
        if not (any(k in f for k in WERTE) or f.get("type") in ("object", "array", "boolean")):
            out.append(f"{p}: no allowed values (enum, const, pattern, minimum, maximum, format)")
        if not (name in schema.get("required", []) or "default" in f or f.get("x-optional")):
            out.append(f"{p}: neither required, default nor x-optional")
        w = f.get("x-wirkung")
        if not isinstance(w, dict):
            out.append(f"{p}: x-wirkung missing")
        else:
            if not isinstance(w.get("kosten"), str) or not w["kosten"]:
                out.append(f"{p}: x-wirkung.kosten missing")
            if "riskClass" not in w or w["riskClass"] not in (None, 0, 1, 2, 3):
                out.append(f"{p}: x-wirkung.riskClass must be 0-3 or null")
            if w.get("aenderbar") not in AENDERBAR:
                out.append(f"{p}: x-wirkung.aenderbar must be one of {AENDERBAR}")
        out += schema_findings(f, p)
    return out


def dig(doc, *keys):
    for k in keys:
        doc = doc.get(k) if isinstance(doc, dict) else None
    return doc


def namen(doc):
    """The account-wide names of a permanent Cell: each rule of namen.json with its prefix (spec 11, "Kontoweite Namen")."""
    praefix = doc["spec"]["namen"]["praefix"]
    return {k: v.replace("<praefix>", praefix) for k, v in json.loads(NAMEN.read_text(encoding="utf-8")).items()}


def eingabe(modul, cell, root=HERE.parents[1]):
    """The input file of root modul (relative to the repository) for a Cell (spec 11, "Eingabe je Cell"): <modul>/eingabe/<cell>.json,
    and <modul>/eingabe.json for the Cell with namen.eingabeOhneCell, whose inputs were made so before E23.321."""
    doc = parse_yaml((root / "infra" / "zellen" / f"{cell}.yaml").read_text(encoding="utf-8"))
    return f"{modul}/eingabe.json" if dig(doc, "spec", "namen", "eingabeOhneCell") is True else f"{modul}/eingabe/{cell}.json"


def datum(value):
    """The date of a lebensdauer value: None for dauerhaft, else a real calendar date YYYY-MM-DD; ValueError for anything else
    (2026-99-99, 2026-02-31, a time, a trailing blank). The one reading of the field every path uses (review k7)."""
    if value == "dauerhaft":
        return None
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError(f"lebensdauer {value} is no calendar date YYYY-MM-DD")
    try:
        return datetime.date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"lebensdauer {value} is no calendar date YYYY-MM-DD") from None


def erste(spec):
    """Cell 01: its states and inputs predate E23.321 (namen.stateOhneWorkspace, namen.eingabeOhneCell)."""
    return dig(spec, "namen", "stateOhneWorkspace") is True or dig(spec, "namen", "eingabeOhneCell") is True


def ende_grund(doc, konto):
    """Why a Cell is no throw-away Cell, or None (spec 11, "Abbau einer Cell"). Decided at birth by its input alone: a real date
    in lebensdauer, no wiederaufbauVon, not Cell 01's markers, not the kontoweiteCell of its account file."""
    name, spec = dig(doc, "metadata", "name"), doc.get("spec", {})
    if "wiederaufbauVon" in spec:
        return f"{name} is a disposable Cell (wiederaufbauVon); infra/cell.sh destroys it by its own rebuild path"
    if erste(spec):
        return f"{name} carries namen.stateOhneWorkspace or namen.eingabeOhneCell (its states and inputs predate E23.321); it is never torn down"
    if not dig(konto, "spec", "kontoweiteCell"):
        return f"the account file of {name} names no kontoweiteCell"
    if dig(konto, "spec", "kontoweiteCell") == name:
        return f"{name} is the kontoweiteCell of account {dig(konto, 'metadata', 'name')}; it is never torn down"
    try:
        date = datum(spec.get("lebensdauer"))
    except ValueError as error:
        return f"{name}: {error}"
    return None if date else f'{name} declares lebensdauer dauerhaft; only a Cell with an end date is torn down (spec 11, "Abbau einer Cell")'


def ende_von(root, cell, identitaet=None):
    """The end date of Cell cell of the repository at root; ValueError with the reason when it is no throw-away Cell. With the
    identity infra/cell stored at its first apply (cell_identity), the stored lebensdauer must equal the input's."""
    doc = parse_yaml((root / "infra" / "zellen" / f"{cell}.yaml").read_text(encoding="utf-8"))
    konto = parse_yaml((root / "infra" / "konten" / f"{dig(doc, 'spec', 'account')}.yaml").read_text(encoding="utf-8"))
    reason = ende_grund(doc, konto)
    if reason:
        raise ValueError(reason)
    if identitaet is not None:
        stored, given = identitaet.get("lebensdauer", "dauerhaft"), doc["spec"]["lebensdauer"]
        if identitaet.get("name") != cell or stored != given:
            raise ValueError(f"the identity infra/cell stored for {identitaet.get('name')} has lebensdauer {stored}, the input of {cell} "
                             f"{given}; throw-away is decided at the first apply (spec 11)")
    return datum(doc["spec"]["lebensdauer"])


def heute():
    return datetime.datetime.now(datetime.timezone.utc).date()


def ausrollbar(date, today):
    """Why a Cell with this end date is not rolled out today, or None: not after its end, not more than ENDE_TAGE days before."""
    if date is None:
        return None
    if date < today:
        return f"lebensdauer {date} lies in the past; a Cell with an end is rolled out only before it"
    if (date - today).days > ENDE_TAGE:
        return f"lebensdauer {date} lies more than {ENDE_TAGE} days after today (Vorschlag); set an end within them"
    return None


def _duration_seconds(value):
    if isinstance(value, str) and re.fullmatch(r"[0-9]+[sm]", value):
        return int(value[:-1]) * (60 if value.endswith("m") else 1)
    return None


def manifest_findings_of(doc, name):
    """Rules of one manifest the schema subset cannot say."""
    out, spec = [], doc.get("spec", {})
    disposable = "wiederaufbauVon" in spec
    if disposable and spec.get("betrieb") not in (None, "wach"):
        out.append(f"{name}: a disposable Cell (wiederaufbauVon) stays wach, as infra/cell/identity.tf requires")
    if disposable and ("namen" in spec or "registry" in spec):
        out.append(f"{name}: a disposable Cell (wiederaufbauVon) has no namen and no registry; it uses those of its owner")
    if disposable and "trustDomain" in spec:
        out.append(f"{name}: a disposable Cell (wiederaufbauVon) has no trustDomain; it keeps that of its owner")
    # Spec 11 "Twin-Identität": a Twin is a further Factory with a role on the test root, which a disposable Cell lacks.
    if disposable and "twins" in spec:
        out.append(f"{name}: a disposable Cell (wiederaufbauVon) declares no spec.twins; it has no test root")
    # Spec 11 "Optionale vCluster-Sicherung": a disposable rebuild Cell runs no backup root.
    if disposable and "vclusterSicherung" in spec:
        out.append(f"{name}: a disposable Cell (wiederaufbauVon) declares no spec.vclusterSicherung")
    if isinstance(spec.get("twins"), list) and spec.get("factory") in spec["twins"]:
        out.append(f"{name}: spec.twins names spec.factory {spec['factory']}; a Twin is a further Factory of the Cell")
    trust = spec.get("trustDomain")
    if isinstance(trust, str) and not (trust == f"{spec.get('typ')}.fabrik" or trust.endswith(f".{spec.get('typ')}.fabrik")):
        out.append(f"{name}: spec.trustDomain {trust} does not end in {spec.get('typ')}.fabrik, the type of the Cell")
    for field in ("namen", "registry", "trustDomain"):
        if not disposable and field not in spec:
            out.append(f"{name}: a permanent Cell names spec.{field}")
    try:
        date = datum(spec.get("lebensdauer"))
    except ValueError as error:
        date = None
        if isinstance(spec.get("lebensdauer"), str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", spec["lebensdauer"]):
            out.append(f"{name}: {error}")
    if date and erste(spec):
        out.append(f"{name}: a Cell with namen.stateOhneWorkspace or namen.eingabeOhneCell keeps lebensdauer dauerhaft; "
                   "throw-away is decided at birth (spec 11)")
    registry = spec.get("registry")
    if isinstance(registry, dict) and (registry.get("account"), registry.get("region")) != (spec.get("account"), spec.get("region")):
        out.append(f"{name}: a registry in another account or region needs a digest-equal copy step, which is not built (spec 11)")
    # infra/cell reads the list without a default for an own registry (spec 11, "Bau-Repositories als Eingabe").
    if isinstance(registry, dict) and registry.get("art") == "eigen" and "bauRepositories" not in registry:
        out.append(f"{name}: registry.art eigen names registry.bauRepositories, the build repositories infra/cell creates (spec 11)")
    if isinstance(registry, dict) and isinstance(registry.get("extraServiceRepositories"), list):
        bau_repos = set(registry.get("bauRepositories") or [])
        for repo in registry["extraServiceRepositories"]:
            if not isinstance(repo, str):
                continue
            if repo in FIXED_SERVICE_REPOSITORIES:
                out.append(f"{name}: registry.extraServiceRepositories names fixed service repository {repo}")
            if repo in bau_repos:
                out.append(f"{name}: registry.extraServiceRepositories overlaps with registry.bauRepositories on {repo}")
    # The repositories carry pfad (infra/cell-module/identity.tf), their consumers do not yet: refused until they do.
    if isinstance(registry, dict) and registry.get("pfad"):
        out.append(f"{name}: registry.pfad {registry['pfad']} is not carried by infra/spiegel.sh, the add-on registry and "
                   "infra/build/run.sh; leave it empty (spec 11)")
    argocd = spec.get("argocd")
    if isinstance(argocd, dict) and isinstance(argocd.get("reconciliationJitter"), str):
        timeout_raw = argocd.get("reconciliationTimeout", "60s")
        t_sec, j_sec = _duration_seconds(timeout_raw), _duration_seconds(argocd["reconciliationJitter"])
        if t_sec is not None and j_sec is not None and j_sec > t_sec:
            out.append(f"{name}: spec.argocd.reconciliationJitter ({argocd['reconciliationJitter']}) must not exceed "
                       f"reconciliationTimeout ({timeout_raw})")
    return out


def manifest_findings(paths, schema):
    out, ports, owners, users, prefixes, stateless, cellless, trusts, kept, borrowed = [], {}, {}, [], {}, {}, [], {}, set(), []
    for path in paths:
        try:
            doc = parse_yaml(path.read_text(encoding="utf-8"))
        except (OSError, YamlError) as err:
            out.append(f"{path.name}: {err}")
            continue
        out += [f"{path.name}: {f}" for f in validate(doc, schema)]
        # One text form, so a line read by a pattern and a line read as YAML never differ (review k7).
        lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.startswith("  lebensdauer:")]
        if len(lines) != 1 or not re.fullmatch(r'  lebensdauer: ("?)(dauerhaft|[0-9]{4}-[0-9]{2}-[0-9]{2})\1', lines[0]):
            out.append(f'{path.name}: the line of lebensdauer is "  lebensdauer: <date or dauerhaft>", nothing after it')
        name, port = dig(doc, "metadata", "name"), dig(doc, "spec", "zugang", "tunnelPort")
        account_file = path.parent.parent / "konten" / f"{dig(doc, 'spec', 'account')}.yaml"
        if dig(doc, "spec", "lebensdauer") != "dauerhaft" and account_file.is_file() and \
                dig(parse_yaml(account_file.read_text(encoding="utf-8")), "spec", "kontoweiteCell") == name:
            out.append(f"{path.name}: the kontoweiteCell of account {dig(doc, 'spec', 'account')} keeps lebensdauer dauerhaft; "
                       "throw-away is decided at birth (spec 11)")
        if name != path.stem:
            out.append(f"{path.name}: metadata.name {name!r} must equal the file name")
        out += manifest_findings_of(doc, path.name)
        # Spec 11 "Twin-Identität" (AK-11-84): a Twin of the Cell is a Twin of its Factory. A Factory manifest holds flow maps
        # parse_yaml does not read, so twinVon is read as a line of its pruefung block; a name without a manifest is only declared.
        twins = dig(doc, "spec", "twins")
        for twin in twins if isinstance(twins, list) else []:
            factory = path.absolute().parents[2] / "blaupause" / "factories" / f"{twin}.yaml"
            if not isinstance(twin, str) or not factory.is_file():
                continue
            von = re.search(r'^  pruefung:\n(?:    .*\n)*?    twinVon: *"?([^"\s]+)"? *$', factory.read_text(encoding="utf-8"), re.M)
            if not von:
                out.append(f"{path.name}: blaupause/factories/{twin}.yaml has no spec.pruefung.twinVon; a Twin is a Factory with pruefung")
            elif von.group(1) != dig(doc, "spec", "factory"):
                out.append(f"{path.name}: twinVon {von.group(1)} of the Twin {twin} is not spec.factory {dig(doc, 'spec', 'factory')}")
        if port is not None:
            if port in ports:
                out.append(f"{path.name}: tunnelPort {port} is also used by {ports[port]}")
            ports[port] = path.name
        # Account-wide names (spec 11): one owner per registry, one prefix and one state without workspace per account.
        account, registry = dig(doc, "spec", "account"), dig(doc, "spec", "registry")
        if isinstance(registry, dict):
            where = f"{registry.get('account')}/{registry.get('region')}/{registry.get('pfad')}"
            if registry.get("art") == "eigen":
                if where in owners:
                    out.append(f"{path.name}: registry {where} is already owned by {owners[where]}; set art: vorhanden or another pfad")
                owners.setdefault(where, path.name)
            else:
                users.append((path.name, where))
        # Spec 10 "Root-Bindung je Cell": no two permanent Cells share a SPIRE trust domain (Vorschlag: per repository, stricter
        # than per account); a throw-away Cell takes one of a permanent Cell of its account, as consumers still name bau.fabrik (E23.339).
        trust = dig(doc, "spec", "trustDomain")
        throw_away = ende_grund(doc, parse_yaml(account_file.read_text(encoding="utf-8")) if account_file.is_file() else {}) is None
        if trust is not None and not throw_away:
            if trust in trusts:
                out.append(f"{path.name}: spec.trustDomain {trust} is also used by {trusts[trust]}")
            trusts.setdefault(trust, path.name)
            kept.add((account, trust))
        elif trust is not None:
            borrowed.append((path.name, account, trust))
        praefix = dig(doc, "spec", "namen", "praefix")
        if praefix is not None:
            if (account, praefix) in prefixes:
                out.append(f"{path.name}: namen.praefix {praefix} is also used by {prefixes[account, praefix]} in account {account}")
            prefixes.setdefault((account, praefix), path.name)
        if dig(doc, "spec", "namen", "stateOhneWorkspace") is True:
            if account in stateless:
                out.append(f"{path.name}: namen.stateOhneWorkspace: account {account} has it already ({stateless[account]}); "
                           "a further Cell keeps its states in its own workspace")
            stateless.setdefault(account, path.name)
        if dig(doc, "spec", "namen", "eingabeOhneCell") is True:
            if cellless:
                out.append(f"{path.name}: namen.eingabeOhneCell: {cellless[0]} has it already; a further Cell reads <root>/eingabe/<cell>.json")
            cellless.append(path.name)
    out += [f"{n}: registry {where} is vorhanden, but no Cell owns it (art: eigen)" for n, where in users if where not in owners]
    out += [f"{n}: spec.trustDomain {trust} of a throw-away Cell is that of no permanent Cell in account {account}; it keeps that of one (spec 10)"
            for n, account, trust in borrowed if (account, trust) not in kept]
    return out + further_factory_findings(paths)


def further_factories(path, spec):
    """The further Factories of a Cell: the keys of keycloak.factories in infra/zentrale/eingabe/<cell>.yaml but spec.factory,
    read line by line (the input has flow lists, which parse_yaml does not read) at the indentation their first key sets, comments
    dropped, and None when keycloak or its factories stand in flow style or in a form this scan does not read (review 18.11.,
    L8, N2 c); an empty "factories: {}" is no Factory."""
    eingabe = path.parent.parent / "zentrale" / "eingabe" / path.name
    # Indentation of keycloak's keys and of the Factory keys, set by their first line (-1 until then); None outside.
    names, keycloak, factories = [], None, None
    for line in eingabe.read_text(encoding="utf-8").splitlines() if eingabe.is_file() else []:
        line = re.sub(r"(^|\s)#.*$", "", line).rstrip()  # a comment, also after a key (review 18.11., N2 c)
        if not line:
            continue
        indent, key = len(line) - len(line.lstrip(" ")), re.fullmatch(r"([A-Za-z][A-Za-z0-9_-]*):(?: +(.*))?", line.strip())
        if indent == 0:
            keycloak = factories = None
            if key and key.group(1) == "keycloak":
                if key.group(2):
                    return None
                keycloak = -1
        elif keycloak is not None:
            keycloak = indent if keycloak == -1 else keycloak
            if indent < keycloak:
                return None
            if indent == keycloak:
                factories = None
                if not key:
                    return None
                if key.group(1) == "factories" and key.group(2) not in (None, "{}"):
                    return None
                factories = -1 if key.group(1) == "factories" and key.group(2) is None else None
            elif factories is not None:
                factories = indent if factories == -1 else factories
                if indent < factories:
                    return None
                if indent == factories:
                    if not key or key.group(2) or not re.fullmatch(r"[a-z][a-z0-9-]*", key.group(1)):
                        return None
                    names.append(key.group(1))
    return [f for f in names if f != spec.get("factory")]


def further_factory_findings(paths):
    """Review 18.11. (A3): a further Factory's lease table leases-<f> and memory mem_<f> (infra/lease, infra/context/memory)
    carry no Cell prefix. Per account they must differ from every name each Cell takes by namen.json from its prefix and
    from those of another Cell's further Factories."""
    taken, further, flow = {}, [], []
    for path in paths:
        try:
            spec = parse_yaml(path.read_text(encoding="utf-8")).get("spec") or {}
        except (OSError, YamlError):
            continue
        if dig(spec, "namen", "praefix") is not None:
            for name in namen({"spec": spec}).values():
                taken.setdefault((spec.get("account"), name), (path.name, f"namen.praefix {spec['namen']['praefix']}"))
        found = further_factories(path, spec)
        if found is None:
            flow.append(f"{path.name}: keycloak.factories of infra/zentrale/eingabe/{path.name} is in flow style; write it block style, "
                        "one key per line")
            continue
        further += [(spec.get("account"), path.name, f) for f in found]
    for account, cell, f in further:
        for name in (f"leases-{f}", f"mem_{f.replace('-', '_')}"):
            taken.setdefault((account, name), (cell, f"its further Factory {f}"))
    return flow + [f"{cell}: further Factory {f} names {name}, which {taken[account, name][0]} names by {taken[account, name][1]}"
            for account, cell, f in further for name in (f"leases-{f}", f"mem_{f.replace('-', '_')}")
            if taken[account, name] != (cell, f"its further Factory {f}")]


def main(argv):
    if argv[:1] == ["--ende"]:
        if len(argv) not in (2, 3):
            print("usage: check.py --ende CELL [IDENTITY_JSON]", file=sys.stderr)
            return 2
        try:
            identitaet = json.loads(pathlib.Path(argv[2]).read_text(encoding="utf-8")) if len(argv) == 3 else None
            print(ende_von(HERE.parents[1], argv[1], identitaet))
        except (OSError, YamlError, ValueError, KeyError, AttributeError) as error:
            print(f"no teardown: {error}", file=sys.stderr)
            return 2
        return 0
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    paths = [pathlib.Path(a) for a in argv] or sorted(HERE.glob("*.yaml"))
    findings = schema_findings(schema) + manifest_findings(paths, schema)
    for line in findings:
        print(line, file=sys.stderr)
    print(f"zellen: {len(paths)} manifest(s), {len(findings)} finding(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
