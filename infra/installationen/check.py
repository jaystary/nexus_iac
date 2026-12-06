#!/usr/bin/env python3
"""Check every installation manifest in infra/installationen against installation.schema.json.

    check.py [MANIFEST...]     default: every infra/installationen/*.yaml; exit 1 on a finding
    check.py --ende INSTALLATION [IDENTITY_JSON]
                               print the end date of a throw-away Cell, exit 2 for every other
                               Cell; IDENTITY_JSON (tofu output -json cell_identity of infra/cell) must carry the same date

Also checks the schema itself: every field carries description, an allowed-value keyword, default or required
(or x-optional), and x-wirkung with kosten, riskClass and aenderbar. The preconditions in infra/cell/identity.tf
stay the second lock; this is the first, before any plan. Manifest schema validation uses the toolchain-pinned
`jv` binary (`validate_schema`); `validate` stays for account and comparison schemas that still use RE2-incompatible patterns.
"""
import datetime
import hashlib
import json
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

try:
    import yaml as _pyyaml
except ImportError:
    _pyyaml = None

HERE = pathlib.Path(__file__).resolve().parent
SCHEMA = HERE / "installation.schema.json"
NAMEN = HERE / "namen.json"
LAYER_PIN = HERE.parent / "installation" / "schema" / "PIN.json"
LAYER_SCHEMA = HERE.parent / "installation" / "schema" / "installation.schema.json"
LAYER_CONTRACT_PIN = HERE.parent / "host" / "chart" / "ci" / "layer-contract" / "PIN.json"
LAYER_CONTRACT_APPS = HERE.parent / "host" / "chart" / "ci" / "layer-contract" / "templates" / "applications.yaml"
KERNEL_PIN = HERE.parent / "host" / "chart" / "ci" / "kernel-contract" / "PIN.json"
KERNEL_CHART = HERE.parent / "host" / "chart" / "ci" / "kernel-contract" / "Chart.yaml.pinned"
KERNEL_SCHEMA = HERE.parent / "host" / "chart" / "ci" / "kernel-contract" / "values.schema.json"
ZENTRALE_VALUES = HERE.parent / "zentrale" / "values.yaml"
AENDERBAR = ("jederzeit", "mit-neuaufbau", "nie")
# shortcut: a throw-away bau Cell is rolled out at most 14 days before its end (Vorschlag), until the owner sets the longest proof run.
ENDE_TAGE = 14
# Experimentierlabor (spec.typ: exp) sandboxes carry a 6-calendar-month TTL (up to 184 days, +2 days margin; Issue #201).
EXP_ENDE_TAGE = 186
SHOP_PROVENANCE_BOOKING_ID_RE = re.compile(r"\Adb-[0-9]{6}\Z")
SHOP_PROVENANCE_SKU_SEAT_LIMITS = {
    "dk-nexus-tenant-exp": 500,
    "dk-nexus-tenant-prod-s": 100,
    "dk-nexus-tenant-prod-m": 500,
}
SHOP_PROVENANCE_KEYS = frozenset({"bookingId", "sku", "seatLimit", "expPromotionHolds"})
SHOP_PROVENANCE_HOLD_ROLES = (
    "betriebsrat",
    "ciso-sicherheit",
    "datenschutzbeauftragte",
    "geschaeftsleitung",
)
SHOP_PROVENANCE_HOLD_REF_RE = re.compile(r"\A[A-Za-z0-9]+(?:[-._:/][A-Za-z0-9]+)*\Z")
SHOP_PROVENANCE_BETRIEBSRAT_FORBIDDEN_RE = re.compile(
    r"(deadline|timeout|deemed|implied|fiktion|fristablauf|stillschweig|verfrist|"
    r"auto[-._:/]?(?:approve|consent|zustimm|accept|grant|pass|release|freigabe))",
    re.IGNORECASE,
)
INSTALLATION_NAME_RE = re.compile(r"\A[a-z][a-z0-9-]{0,19}[a-z0-9]\Z")
# shortcut: the identity host is Keycloak's own Service name, since no CoreDNS rewrite to another name is built (SPEC 4.2);
# replace when infra/cell writes that rewrite.
IDENTITY_HOST = "keycloak.zentrale.svc.cluster.local"
# Fixed runtimes.sandboxed emitted by infra/installation/main.tf; workspace-controller requires it in runtimes.allowed.
SANDBOXED_RUNTIME = "kata-clh-runtime-rs"
WERTE = ("enum", "const", "pattern", "minimum", "maximum", "exclusiveMinimum", "format")
DEFAULT_SANDBOXED_FAMILIES = ["m7i"]
# AWS EC2 nested virtualization supported families (x86_64 Intel on Nitro),
# excluding hyphenated -flex families rejected by the layer schema (^[a-z][a-z0-9]{1,15}$):
# https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/amazon-ec2-nested-virtualization.html (read 2026-11-25)
NESTED_VIRTUALIZATION_FAMILIES = frozenset({
    "m7i", "m8i", "m8id",
    "c7i", "c8i", "c8id",
    "r7i", "r7iz", "r8i", "r8id", "x8i",
    "i7i", "i7ie",
})
# x86_64 EC2 families offering .metal sizes in eu-central-1 (AWS EC2 price list, 2026-11-24;
# excludes Graviton/ARM families such as m7g because kata-deploy ships amd64 shims only).
X86_METAL_FAMILIES = frozenset({
    "c5", "c5d", "c5n", "c6a", "c6i", "c6id", "c6in", "c7a", "c7i", "c8a", "c8i", "c8id",
    "i3", "i3en", "i4i", "i7i", "i7ie",
    "m5", "m5d", "m5dn", "m5n", "m5zn", "m6a", "m6i", "m6id", "m6idn", "m6in", "m7a", "m7i", "m8a", "m8azn", "m8i", "m8id",
    "r5", "r5b", "r5d", "r5dn", "r5n", "r6a", "r6i", "r6id", "r6idn", "r6in", "r7a", "r7i", "r7iz", "r8a", "r8i", "r8id",
    "x2idn", "x2iedn", "x8i", "z1d",
})
_JV = None

# Synthetic / test key identifier pattern and denylisted RFC 8032 / trivial-seed / committed synthetic Ed25519 keys (Issue #136).
SYNTHETIC_KEY_ID_RE = re.compile(
    r"(?:(?:^|[-:/._])(?:test|testing|tst|dev|demo|mock|fake|synthetic|dummy|sandbox|fixture)s?[0-9]*(?:$|[-:/._])|"
    r"dev[-_]?key|local[-_]?dev)",
    re.IGNORECASE,
)
OWNER_TEAM_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9._-]{0,62}[A-Za-z0-9])?$")
BCL_PATH_RE = re.compile(r"^/[A-Za-z0-9][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]+)*(?:/[A-Za-z0-9][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]+)*)*$")
FORGEJO_BCL_URL_RE = re.compile(
    r"^https://forgejo\.zentrale\.svc\.cluster\.local:8444/"
    r"[A-Za-z0-9][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]+)*(?:/[A-Za-z0-9][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]+)*)*$"
)
FORGE_OIDC_CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
FORGE_OIDC_SINGLE_SCOPE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
FORGE_OIDC_AUDIENCE_RE = re.compile(r"^[!-~]+$")
FORGE_OIDC_RESERVED_SCOPES = frozenset({
    "openid", "basic", "profile", "email", "address", "phone", "offline_access",
    "roles", "web-origins", "microprofile-jwt", "acr", "organization",
    "service_account", "kc-admin-api", "realm-management",
})
SUBJECT_HMAC_OWNED_SECRET_RE = re.compile(r"^kern-subject-hmac-keys(?:-v[0-9]+)?$")
CORE_BANNED_PUBLIC_KEY_FINGERPRINTS = frozenset({
    "0000000000000000000000000000000000000000000000000000000000000000",
    # Canonical Ed25519 small-order torsion point encodings (kernel-keys VerifyingKey::is_weak enforces full point decompression)
    "0100000000000000000000000000000000000000000000000000000000000000",
    "c7176a703d4dd84fba3c0b760d10670f2a2053fa2c39ccc64ec7fd7792ac037a",
    "26e8958fc2b227b045c3f489f2ef98f0d5dfac05d3c63339b13802886d53fc05",
    "ecffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f",
    "26e8958fc2b227b045c3f489f2ef98f0d5dfac05d3c63339b13802886d53fc85",
    "0000000000000000000000000000000000000000000000000000000000000080",
    "c7176a703d4dd84fba3c0b760d10670f2a2053fa2c39ccc64ec7fd7792ac03fa",
    # Well-known trivial seeds (0x00*32, 0x01*32, 0xff*32)
    "3b6a27bcceb6a42d62a3a8d02a6f0d73653215771de243a63ac048a18b59da29",
    "8a88e3dd7409f195fd52db2d3cba5d72ca6709bf1d94121bf3748801b40f6f5c",
    "69b86c57a37e5888c4b11525008b18a331f0a69d0b1a9cf3a159f47b7d53a1d2",
    # RFC 8032 section 7.1 published Ed25519 test vector public keys
    "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a",
    "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c",
    "fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025",
    "278117fc144c72340f67d0f2316e8386ceffbf2b2428c9c51fef7c597f1d426e",
    "ec172b93ad5e563bf4932c70e1245034c35467ef2efd4d64ebf819683467e2bf",
    # Additional committed test/stage3 fixture public keys (never exempt)
    "f372a6b2eb59ed0aa67b247394c25fbf9fd54ea5f3710ae09e1d4d444755a46c",
    "f430e5b52b193f69bc770315ea686e94a5fcc7237c70c296443cc8f1d8d5fbaf",
})
STAGING_SYNTHETIC_RULE_RELEASE_PUBS = frozenset({
    # Committed synthetic rule-release fixture keys (exempt strictly on non-prod with allowStagingSyntheticKeys: true)
    "2e87aa80b909a247f2603207bf543b622694ba75e91ecb6028e3fd78807ee85b",
    "3e7d5a46937aebc08e274c6b30b27c801adca647fcc3fb77ee909c7533cff351",
    "985693de8dcbf05fd3f8cf4fcbf0cdda93869158fa6e3cdf32453ecf4c173e6a",
    "6fe307ea165bb2f7a2a004d3cbfdc25aec868a1005843ed1d16033ff3d7cd80e",
    "b1e8c83a6f2061b3700daa6074cf43ad79c8f28bb10a77ef91e22d37d632ca42",
    "a3028711be24ee0d044229d9cbb68b6c70bcb3c98e414ca83aca9299bf7eb697",
    "28993ae229fb0347ef9bd73c1959ae5a5646cd42be0f8ba4993f0c719cb7c458",
    "634102b32ef31cc389bb0a5c95abd3309dd7f64f0347facac2e90c75b940f95f",
    "01a67117201bc53441de4db50040af50fd7f6ccac4a30b81f3630d24482e7ff6",
    "46c84e96867d8da8bf720f16cfa1de3ca319250e7bae894415b41f8bb994940c",
    "0eddbda121b5cb7e77dc9708e204b7cf98ff15d2a19ad27bc2271a75ccc67a80",
    "7436a0df1d9be970154d03df4ed9527e58f7787db0c13868936c5a050415278f",
    "97d689c9306ab3a1d6db795227e7cdaf4a21b9e1b1b74c3635bdd0635e377ac4",
    "b34e225a0e931a4543edc4dd36c8a7a36a62199f1825a703652af8b4546d0a34",
    "5686dbc525fa3ff5d7d89710fb438f2d6d54ad367207bfcc7f9f708800681da0",
    "0431959508cc22af66431884fb2b8c9a5f4098f3e703c89e1849ca84caf133dd",
    "0a3f5895f554d6b6b781ad1944c56811fa19de1d2becbd3afd82a45eceb305d2",
})
BANNED_PUBLIC_KEY_FINGERPRINTS = CORE_BANNED_PUBLIC_KEY_FINGERPRINTS | STAGING_SYNTHETIC_RULE_RELEASE_PUBS


class YamlError(Exception):
    pass


def scalar(text, n):
    text = text.strip()
    if text.startswith('"'):
        m = re.fullmatch(r'("(?:[^"\\]|\\.)*")\s*(#.*)?', text)
        if not m:
            raise YamlError(f"line {n}: bad quoted string")
        return json.loads(m.group(1))
    if text.startswith("'"):
        m = re.fullmatch(r"'((?:[^']|'')*)'\s*(#.*)?", text)
        if not m:
            raise YamlError(f"line {n}: bad single-quoted string")
        return m.group(1).replace("''", "'")
    text = re.split(r"\s#", text, maxsplit=1)[0].strip()
    if text == "[]":
        return []
    if text == "{}":
        return {}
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


# shortcut: reads only what infra/installationen manifests and the account files use (nested maps, lists of scalars or maps, plain and double-quoted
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
                if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*:(\s.*)?", body[2:]):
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
            # A key may hold dots, underscores, and hyphens (instance types, CEL names like evidenz.code.pull_request),
            # or be double-quoted JSON (numeric ring ids such as "0", Gate paths/checks such as "enterprise/*").
            m = re.fullmatch(r'(?:("(?:[^"\\]|\\.)*")|([A-Za-z][A-Za-z0-9._-]*)):(?:\s+(.*))?', body)
            if not m or body.startswith("- "):
                raise YamlError(f"line {n}: not 'key: value'")
            key = json.loads(m[1]) if m[1] is not None else m[2]
            rest = m[3]
            if key in out:
                raise YamlError(f"line {n}: key {key} twice")
            i += 1
            if rest and not rest.startswith("#"):
                out[key] = scalar(rest, n)
            elif i < len(rows) and rows[i][1] > indent:
                out[key], i = block(i, rows[i][1])
            else:
                raise YamlError(f"line {n}: {key} has no value")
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
    """Violations of the JSON Schema subset used by account and comparison schemas (infra/konten, tools/ausrollen)."""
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
            elif isinstance(schema.get("additionalProperties"), dict):
                out += validate(v, schema["additionalProperties"], f"{path}.{k}")
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            out.append(f"{path}: fewer than {schema['minItems']} items")
        if schema.get("uniqueItems") and len(set(map(json.dumps, value))) != len(value):
            out.append(f"{path}: duplicate items")
        for i, v in enumerate(value):
            out += validate(v, schema.get("items", {}), f"{path}[{i}]")
    return out


def _jv_bin():
    global _JV
    if _JV is None:
        found = shutil.which("jv")
        if not found:
            tc = subprocess.check_output(
                [sys.executable, str(HERE.parents[1] / "tools" / "toolchain" / "fetch.py"), "--dir"],
                text=True,
            ).strip()
            cand = pathlib.Path(tc) / "bin" / "jv"
            if not cand.is_file():
                raise RuntimeError("required toolchain binary jv not found; run make toolchain")
            found = str(cand)
        _JV = found
    return _JV


def validate_schema(doc, schema_path=SCHEMA):
    """Validate doc against installation.schema.json with the toolchain-pinned Draft 2020-12 validator jv."""
    with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8", delete=False) as tmp:
        json.dump(doc, tmp)
        tmp_path = pathlib.Path(tmp.name)
    try:
        proc = subprocess.run([_jv_bin(), str(schema_path), str(tmp_path)], capture_output=True, text=True, check=False)
    finally:
        tmp_path.unlink(missing_ok=True)
    if proc.returncode == 0:
        return []
    out = []
    for raw in (proc.stdout + "\n" + proc.stderr).splitlines():
        if raw.startswith("- at "):
            m = re.match(r"^- at '([^']*)':\s*(.*)$", raw)
            if m:
                loc = "$" + "".join(f"[{p}]" if p.isdigit() else f".{p}" for p in m.group(1).split("/") if p)
                out.append(f"{loc}: {m.group(2)}")
            else:
                out.append(raw.strip())
        elif raw.startswith("  ") and raw.strip().startswith("- at ") and out:
            m = re.match(r"^- at '([^']*)':\s*(.*)$", raw.strip())
            detail = m.group(2) if m else raw.strip()
            out[-1] = f"{out[-1]} ({detail})"
    return out or [(proc.stdout + proc.stderr).strip() or f"jv exited {proc.returncode}"]


def schema_findings(schema, path="$"):
    """The parts every field carries."""
    out = []
    for name, f in schema.get("properties", {}).items():
        p = f"{path}.{name}"
        if not f.get("description"):
            out.append(f"{p}: description missing")
        one_of = f.get("oneOf")
        one_of_ok = (
            isinstance(one_of, list)
            and bool(one_of)
            and all(isinstance(b, dict) and (any(k in b for k in WERTE) or b.get("type") in ("object", "array", "boolean")) for b in one_of)
        )
        if not (any(k in f for k in WERTE) or f.get("type") in ("object", "array", "boolean") or one_of_ok):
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
        if isinstance(one_of, list):
            for idx, branch in enumerate(one_of):
                if isinstance(branch, dict):
                    out += schema_findings(branch, f"{p}[oneOf:{idx}]")
    return out


def dig(doc, *keys):
    for k in keys:
        doc = doc.get(k) if isinstance(doc, dict) else None
    return doc


def namen(doc):
    """The account-wide names of a permanent Cell: each rule of namen.json with its prefix."""
    praefix = doc["spec"]["namen"]["praefix"]
    return {k: v.replace("<praefix>", praefix) for k, v in json.loads(NAMEN.read_text(encoding="utf-8")).items()}


def eingabe(modul, installation):
    """The input file of root modul (relative to the repository) for an installation: <modul>/eingabe/<installation>.json."""
    return f"{modul}/eingabe/{installation}.json"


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


def ende_grund(doc, konto):
    """Why a Cell is no throw-away Cell, or None. Decided at birth by its input alone: a real date
    in lebensdauer, no wiederaufbauVon, not the kontoweiteInstallation of an account of ours. The same closed rule as endet in
    infra/root.hcl and infra/cell/identity.tf: whatever it cannot read keeps the installation."""
    name, spec = dig(doc, "metadata", "name"), doc.get("spec", {})
    if "wiederaufbauVon" in spec:
        return f"{name} is a disposable Cell (wiederaufbauVon); infra/cell.sh destroys it by its own rebuild path"
    objekte = dig(konto, "spec", "kontoObjekte")
    if objekte not in ("eigen", "vorhanden"):
        return f"the account file of {name} names no spec.kontoObjekte (eigen or vorhanden)"
    # In an account whose account-wide objects another repository owns (kontoObjekte: vorhanden) no installation here owns them.
    if objekte == "eigen" and not dig(konto, "spec", "kontoweiteInstallation"):
        return f"the account file of {name} names no kontoweiteInstallation"
    if objekte == "eigen" and dig(konto, "spec", "kontoweiteInstallation") == name:
        return f"{name} is the kontoweiteInstallation of account {dig(konto, 'metadata', 'name')}; it is never torn down"
    try:
        date = datum(spec.get("lebensdauer"))
    except ValueError as error:
        return f"{name}: {error}"
    return None if date else f'{name} declares lebensdauer dauerhaft; only a Cell with an end date is torn down (spec 11, "Abbau einer Cell")'


def ende_von(root, cell, identitaet=None):
    """The end date of Cell cell of the repository at root; ValueError with the reason when it is no throw-away Cell. With the
    identity infra/cell stored at its first apply (cell_identity), the stored lebensdauer must equal the input's."""
    doc = parse_yaml((root / "infra" / "installationen" / f"{cell}.yaml").read_text(encoding="utf-8"))
    konto = parse_yaml((root / "infra" / "konten" / f"{dig(doc, 'spec', 'account')}.yaml").read_text(encoding="utf-8"))
    reason = ende_grund(doc, konto)
    if reason:
        raise ValueError(reason)
    if dig(doc, "spec", "betrieb") == "schlaf":
        raise ValueError(f"{cell} sleeps (spec.betrieb: schlaf) and its teardown needs the cluster: wake it first "
                         f"(tools/ausrollen/ausserhalb-iac.md, Sleeping and waking an installation)")
    if identitaet is not None:
        stored, given = identitaet.get("lebensdauer", "dauerhaft"), doc["spec"]["lebensdauer"]
        if identitaet.get("name") != cell or stored != given:
            raise ValueError(f"the identity infra/cell stored for {identitaet.get('name')} has lebensdauer {stored}, the input of {cell} "
                             f"{given}; throw-away is decided at the first apply (spec 11)")
    return datum(doc["spec"]["lebensdauer"])


def heute():
    return datetime.datetime.now(datetime.timezone.utc).date()


def ausrollbar(date, today, typ=None):
    """Why a Cell with this end date is not rolled out today, or None: not after its end, not more than ENDE_TAGE days before (or EXP_ENDE_TAGE for spec.typ == 'exp')."""
    if date is None:
        return None
    if date < today:
        return f"lebensdauer {date} lies in the past; a Cell with an end is rolled out only before it"
    if typ is not None and typ not in ("bau", "exp", "prod"):
        return f"spec.typ {typ!r} is unknown; cannot determine rollout window"
    limit = EXP_ENDE_TAGE if typ == "exp" else ENDE_TAGE
    if (date - today).days > limit:
        return f"lebensdauer {date} lies more than {limit} days after today (Vorschlag); set an end within them"
    return None


def ausrollbar_von(root, cell, today=None):
    """Check whether installation cell under root is within its rollout TTL window (ENDE_TAGE for bau/prod, EXP_ENDE_TAGE for exp); raise ValueError if refused."""
    if not isinstance(cell, str) or not INSTALLATION_NAME_RE.fullmatch(cell):
        raise ValueError(f"installation name {cell!r} is not a valid manifest name")
    doc = parse_yaml((root / "infra" / "installationen" / f"{cell}.yaml").read_text(encoding="utf-8"))
    spec = doc.get("spec")
    if not isinstance(spec, dict):
        raise ValueError(f"{cell}: missing spec mapping")
    end_date = datum(spec.get("lebensdauer"))
    reason = ausrollbar(end_date, heute() if today is None else today, typ=spec.get("typ"))
    if reason:
        raise ValueError(reason)
    return end_date


def _duration_seconds(value):
    if isinstance(value, str) and re.fullmatch(r"[0-9]+[sm]", value):
        return int(value[:-1]) * (60 if value.endswith("m") else 1)
    return None


def _memory_mib(value):
    if isinstance(value, str):
        m = re.fullmatch(r"([1-9][0-9]*)(Mi|Gi)", value)
        if m:
            n = int(m.group(1))
            return n * 1024 if m.group(2) == "Gi" else n
    return None


def _cpu_millicores(value):
    if isinstance(value, str):
        if re.fullmatch(r"[1-9][0-9]*m", value):
            return int(value[:-1])
        if re.fullmatch(r"[1-9][0-9]*(?:\.[0-9]{1,3})?", value):
            return int(round(float(value) * 1000))
    return None


RULE_STORE_DB_SECRETS = (
    "rule-store-migrator-db",
    "rule-store-auditor-db",
    "rs-writer-db",
    "rs-reader-db",
    "rs-idp-sync-db",
    "rs-declass-db",
    "t6-rs-writer-db",
    "t6-rs-reader-db",
    "t6-declass-db",
    "vertrag-writer-db",
    "vertrag-reader-db",
    "receipt-registrar-db",
    "cohort-publisher-db",
    "gate-batch-prover-db",
    "audit-verifikator-db",
)

# Conservative RDS max_connections per instance class (proposal: lower than nominal RAM/9531392 due to RDS DBInstanceClassMemory) + 40 headroom (proposal).
RDS_CLASS_MAX_CONNECTIONS = {
    "db.t4g.micro": 80,
    "db.t4g.small": 190,
    "db.t4g.medium": 400,
    "db.m7g.large": 840,
    "db.m7g.xlarge": 1700,
    "db.m7g.2xlarge": 3450,
    "db.m7g.4xlarge": 5000,
}


def _canonical_json_bytes(value):
    """RFC 8785 canonical JSON for Gate bundles and key lists (UTF-16 code unit key order, zero whitespace, no HTML escaping)."""
    if isinstance(value, dict):
        items = sorted(value.items(), key=lambda kv: kv[0].encode("utf-16-be"))
        inner = ",".join(f"{json.dumps(k, ensure_ascii=False)}:{_canonical_json_bytes(v).decode('utf-8')}" for k, v in items)
        return ("{" + inner + "}").encode("utf-8")
    if isinstance(value, list):
        return ("[" + ",".join(_canonical_json_bytes(v).decode("utf-8") for v in value) + "]").encode("utf-8")
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


OPERATOR_CELL_CALLS = frozenset({"archive", "checkpoint", "checkpoint-proof", "publish", "sim-clock"})
OPERATOR_FACTORY_CALLS = frozenset({
    "authority/compare", "authority/directory",
    "flows", "holds", "lease-check", "lease-release", "lease-renew", "lease-take",
    "mode", "set-mode", "signals", "staging", "staging-read", "stream-open", "stream-quiesce", "stream-resume",
})
OPERATOR_FACTORY_TASK_CALLS = frozenset({"budget", "budgets", "usage-append"})
OPERATOR_CAP_CALLS = frozenset({"fold", "link", "project", "records", "withdraw"})
OPERATOR_CAP_XOR_FACTORY_CALLS = frozenset({"lift", "stop"})
OPERATOR_DECISION_OBJ_CALLS = frozenset({"decision-ask", "decision-calibrate", "decision-label"})
OPERATOR_GATE_KINDS = frozenset({"code", "pointer", "authority", "pin"})


OPERATOR_STREAM_ADMITTED_CALLS = frozenset({
    "budget", "budgets", "flows", "fold", "lift", "project", "records", "replay-export", "signals", "stop",
    "stream-open", "stream-quiesce", "stream-resume", "usage-append",
})
# Reserved host and Kubernetes namespaces that W1 binding adapter names must never collide with (SPEC 4.11, Issue #49).
RESERVED_HOST_NAMESPACES = frozenset({
    "agentgateway-system",
    "argocd",
    "cert-manager",
    "core",
    "core-gateway",
    "default",
    "external-secrets",
    "karpenter",
    "kata-system",
    "kube-node-lease",
    "kube-public",
    "kube-system",
    "observability",
    "rule-store",
    "spire",
    "zentrale",
})
D21_W2_GATE_CLASS_FLOORS = (
    ("installation.yaml", 3),
    ("tombstones.yaml", 3),
    ("enterprise/*", 3),
    ("kernel/enterprise.generated.yaml", 2),
    ("budgets.yaml", 3),
)
W1_ADAPTER_GATE_CLASS_FLOORS = (
    ("adapters/*/adapter.yaml", 3),
    ("adapters/*/binding.json", 2),
    ("adapters/*/keys.json", 2),
)
W3_SCHEDULER_GATE_CLASS_FLOORS = (
    ("schedulers/*/scheduler.yaml", 3),
)


RESERVED_MODEL_NAMESPACES = RESERVED_HOST_NAMESPACES | {"kosten"}
MODEL_API_FORMATS = frozenset({"Completions", "Responses", "Messages", "SystemOne"})
# OD-NS-09 normative data-class lattices: canonical 5-class German enterprise lattice vs. standalone non-enterprise English fixture.
ENTERPRISE_DATA_CLASSES = ("public", "normal", "vertraulich", "streng-vertraulich", "besonders")
STANDALONE_ENGLISH_DATA_CLASSES = ("public", "normal", "confidential")
LEGACY_TRANSITION_DATA_CLASSES = ("public", "normal", "confidential", "vertraulich", "streng-vertraulich", "besonders")
GERMAN_DATA_CLASSES = frozenset({"vertraulich", "streng-vertraulich", "besonders"})


def _validate_operator_call(
    name, idx, entry, ctrl_spiffe, stream_prefix, stream_pattern, factory,
    sched_exact=None, sched_prefix=None, *,
    kernel_spiffe=None, td=None, inst_typ=None, sim_mode=False,
    stream_exact=None, adapter_exact=None, adapter_prefix=None,
):
    """Enforce nexus_v2@60f28c5+ _input.tpl, kernel-node config.rs, and lib.rs headless()/beyond() guards (incl. N11d staging/staging-read & N61 sim-clock) on one spec.core.operatorCalls entry."""
    out = []
    if not isinstance(entry, dict):
        return out
    subj = entry.get("subject")
    call = entry.get("call")
    cap = entry.get("capability", "")
    obj = entry.get("objectType", "")
    tasks = entry.get("tasks")
    prefix = f"{name}: spec.core.operatorCalls[{idx}]"
    subj_flagged = False
    if isinstance(subj, str):
        subj_lower = subj.lower()
        stream_prefix_lower = stream_prefix.lower() if isinstance(stream_prefix, str) else None
        if ctrl_spiffe is not None and subj == ctrl_spiffe:
            out.append(f"{prefix}.subject must not be the controller SPIFFE ID {ctrl_spiffe!r}")
            subj_flagged = True
        elif sched_exact is not None and (subj_lower == sched_exact or subj_lower.startswith(sched_prefix)):
            out.append(f"{prefix}.subject {subj!r} must not grant rights to a reserved scheduler SPIFFE ID")
            subj_flagged = True
        elif "{stream}" in subj:
            if stream_pattern is not None and subj != stream_pattern:
                out.append(f"{prefix}.subject {subj!r} must not bind {{stream}} outside {stream_pattern!r}")
                subj_flagged = True
            elif isinstance(call, str) and call not in OPERATOR_STREAM_ADMITTED_CALLS:
                out.append(f"{prefix}.subject {subj!r} binds a Stream for Cell/Factory-wide call {call!r} (refused by kernel beyond())")
                subj_flagged = True
        elif (
            (stream_exact is not None and subj_lower == stream_exact)
            or (stream_prefix_lower is not None and subj_lower.startswith(stream_prefix_lower))
        ) and isinstance(call, str) and call not in OPERATOR_STREAM_ADMITTED_CALLS:
            out.append(f"{prefix}.subject {subj!r} must not grant Cell/Factory-wide call {call!r} to a Stream identity")
            subj_flagged = True
        elif any(ch in subj for ch in ("{", "}", "*")):
            out.append(f"{prefix}.subject {subj!r} must not contain '{{', '}}' or '*' placeholders")
            subj_flagged = True
    if not isinstance(call, str):
        return out
    if call == "sim-clock":
        if inst_typ == "prod":
            out.append(f"{prefix} (sim-clock) is forbidden when spec.typ is 'prod' (C11)")
        elif not sim_mode:
            out.append(f"{prefix} (sim-clock) requires spec.core.simMode: true")
        if isinstance(subj, str) and not subj_flagged:
            subj_lower = subj.lower()
            td_prefix = f"spiffe://{td}/" if isinstance(td, str) else None
            if kernel_spiffe is not None and subj == kernel_spiffe:
                out.append(f"{prefix} (sim-clock).subject must not be the kernel SPIFFE ID {kernel_spiffe!r}")
            elif adapter_exact is not None and (subj_lower == adapter_exact or subj_lower.startswith(adapter_prefix)):
                out.append(f"{prefix} (sim-clock).subject {subj!r} must not grant rights to a reserved adapter SPIFFE ID")
            elif td_prefix is not None and (not subj.startswith(td_prefix) or subj == td_prefix):
                out.append(f"{prefix} (sim-clock).subject {subj!r} must be a fixed non-stream SPIFFE ID under {td_prefix!r}")
            elif td_prefix is not None:
                segs = subj[len(td_prefix):].split("/")
                if any(s in ("", ".", "..") or not re.fullmatch(r"[A-Za-z0-9._-]+", s) for s in segs):
                    out.append(f"{prefix} (sim-clock).subject {subj!r} contains an invalid SPIFFE path segment")
    if call in ("staging", "staging-read"):
        if isinstance(subj, str) and not subj_flagged and "spiffe://" in subj.lower():
            out.append(
                f"{prefix} ({call}).subject {subj!r} must not grant human-only staging call to a SPIFFE identity (N11d)"
            )
    if not isinstance(cap, str) or not isinstance(obj, str):
        return out
    asks = call in OPERATOR_FACTORY_TASK_CALLS or call in OPERATOR_DECISION_OBJ_CALLS or call == "decision-cut"
    if call in OPERATOR_CELL_CALLS:
        if cap or obj:
            out.append(f"{prefix} ({call}) requires empty capability and objectType")
    elif call in OPERATOR_FACTORY_CALLS or call in OPERATOR_FACTORY_TASK_CALLS:
        if cap or not obj:
            out.append(f"{prefix} ({call}) requires empty capability and non-empty objectType")
        elif isinstance(factory, str) and obj != factory:
            out.append(f"{prefix} ({call}).objectType {obj!r} must equal spec.factory {factory!r}")
    elif call == "gate":
        if cap or obj not in OPERATOR_GATE_KINDS:
            out.append(f"{prefix} (gate) requires empty capability and objectType in {sorted(OPERATOR_GATE_KINDS)}")
    elif call in OPERATOR_CAP_CALLS or call == "decision-cut":
        if not cap or obj:
            out.append(f"{prefix} ({call}) requires non-empty capability and empty objectType")
    elif call in OPERATOR_CAP_XOR_FACTORY_CALLS:
        if bool(cap) == bool(obj):
            out.append(f"{prefix} ({call}) requires exactly one of capability or objectType")
        elif obj and isinstance(factory, str) and obj != factory:
            out.append(f"{prefix} ({call}).objectType {obj!r} must equal spec.factory {factory!r}")
    elif call == "replay-export":
        if not cap or not obj:
            out.append(f"{prefix} (replay-export) requires non-empty capability and objectType")
        elif isinstance(factory, str) and obj != factory:
            out.append(f"{prefix} (replay-export).objectType {obj!r} must equal spec.factory {factory!r}")
    elif call in OPERATOR_DECISION_OBJ_CALLS:
        if cap or not obj:
            out.append(f"{prefix} ({call}) requires empty capability and non-empty objectType")
    if asks:
        if not isinstance(tasks, list) or not tasks:
            out.append(f"{prefix} ({call}) requires non-empty tasks")
        else:
            streamed = call in OPERATOR_FACTORY_TASK_CALLS
            for t_idx, task in enumerate(tasks):
                if not isinstance(task, str):
                    continue
                rest = task.replace("{stream}", "", 1) if streamed else task
                if not task or "{" in rest or "}" in rest:
                    out.append(f"{prefix}.tasks[{t_idx}] {task!r} has invalid placeholder for {call}")
    elif tasks is not None:
        out.append(f"{prefix} ({call}) must not set tasks")
    return out


def _parse_rfc3339_z(value):
    """Parse a strict UTC RFC 3339 calendar timestamp into integer milliseconds since epoch (matching kernel-core instant), or raise ValueError."""
    if not isinstance(value, str):
        raise ValueError("not a string")
    m = re.fullmatch(r"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})(?:\.([0-9]{1,9}))?Z", value)
    if not m:
        raise ValueError(f"{value!r} is not a UTC RFC 3339 timestamp")
    dt = datetime.datetime.fromisoformat(m.group(1) + "+00:00")
    frac_ms = int((m.group(2) or "").ljust(3, "0")[:3])
    return int(dt.timestamp()) * 1_000 + frac_ms


def _parse_calendar_date(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError(f"{value!r} is not a YYYY-MM-DD calendar date")
    return datetime.date.fromisoformat(value)


def sandboxed_family_check(prefix, sandboxed, strict_types=False):
    """Validate spec.knoten.sandboxed families against nestedVirtualization; return (nested, supported_families, findings)."""
    if not isinstance(sandboxed, dict):
        return None, [], ([f"{prefix}spec.knoten.sandboxed must be a mapping"] if strict_types else [])
    nested = sandboxed["nestedVirtualization"] if "nestedVirtualization" in sandboxed else True
    families = sandboxed["instanceFamilies"] if "instanceFamilies" in sandboxed else DEFAULT_SANDBOXED_FAMILIES
    if not isinstance(nested, bool):
        return None, [], ([f"{prefix}spec.knoten.sandboxed.nestedVirtualization {nested!r} must be a boolean"] if strict_types else [])
    if not isinstance(families, list) or not families or not all(isinstance(f, str) and f for f in families):
        return None, [], ([f"{prefix}spec.knoten.sandboxed.instanceFamilies must be a non-empty list of family names"] if strict_types else [])
    if strict_types and len(families) > 16:
        return None, [], [f"{prefix}spec.knoten.sandboxed.instanceFamilies must contain at most 16 entries"]
    allowed = NESTED_VIRTUALIZATION_FAMILIES if nested else X86_METAL_FAMILIES
    why = "AWS EC2 nested virtualization (x86_64)" if nested else "x86_64 bare-metal (.metal) Kata pools"
    supported, findings = [], []
    for family in families:
        if not strict_types and not re.fullmatch(r"[a-z][a-z0-9]{1,15}", family):
            continue
        if family not in allowed:
            findings.append(f"{prefix}spec.knoten.sandboxed.instanceFamilies includes {family!r}, which does not support {why}")
        else:
            supported.append(family)
    return nested, supported, findings


def layer_pin_commit():
    return json.loads(LAYER_PIN.read_text(encoding="utf-8"))["commit"]


def layer_contract_pin_commit():
    return json.loads(LAYER_CONTRACT_PIN.read_text(encoding="utf-8"))["commit"]


def layer_contract_key_authority_findings(pin_path=None, apps_path=None, layer_pin_path=None):
    """Verify layer-contract/PIN.json controllerKeyAuthority type, templates/applications.yaml SHA-256, and commit lockstep with infra/installation/schema/PIN.json (Issue #187)."""
    p_path = LAYER_CONTRACT_PIN if pin_path is None else pathlib.Path(pin_path)
    a_path = LAYER_CONTRACT_APPS if apps_path is None else pathlib.Path(apps_path)
    l_path = LAYER_PIN if layer_pin_path is None else pathlib.Path(layer_pin_path)
    out = []
    pin = json.loads(p_path.read_text(encoding="utf-8"))
    layer_pin = json.loads(l_path.read_text(encoding="utf-8"))
    if "controllerKeyAuthority" in pin and not isinstance(pin["controllerKeyAuthority"], bool):
        out.append(
            f"layer-contract: PIN.json controllerKeyAuthority must be a boolean when present (got {pin['controllerKeyAuthority']!r})"
        )
    if pin.get("commit") != layer_pin.get("commit"):
        out.append(
            f"layer-contract: PIN.json commit ({pin.get('commit')!r}) differs from infra/installation/schema/PIN.json ({layer_pin.get('commit')!r})"
        )
    expected_sha = dig(pin, "files", "templates/applications.yaml")
    actual_sha = hashlib.sha256(a_path.read_bytes()).hexdigest()
    if not isinstance(expected_sha, str) or actual_sha != expected_sha:
        out.append(
            f"layer-contract: templates/applications.yaml sha256 ({actual_sha}) does not match PIN.json ({expected_sha!r})"
        )
    return out


def layer_supports_key_authority(pin_path=None, apps_path=None, layer_pin_path=None):
    """True once verified layer-contract/PIN.json matches infra/installation/schema/PIN.json commit and sets controllerKeyAuthority: true (KeyAuthority-aware workspace-controller; Issue #187)."""
    if layer_contract_key_authority_findings(pin_path=pin_path, apps_path=apps_path, layer_pin_path=layer_pin_path):
        return False
    p_path = LAYER_CONTRACT_PIN if pin_path is None else pathlib.Path(pin_path)
    return json.loads(p_path.read_text(encoding="utf-8")).get("controllerKeyAuthority") is True


def layer_contract_supports_mcp_ingress(apps_path=None):
    """True once the pinned workspace layer boundary chart (`infra/host/chart/ci/layer-contract/templates/applications.yaml`)
    passes PIN.json SHA-256 verification and renders both receiving-side MCP objects (`allow-app-mcp-ingress` and `allow-entry-mcp-backend`)."""
    if apps_path is None:
        raw = LAYER_CONTRACT_APPS.read_bytes()
        pin = json.loads(LAYER_CONTRACT_PIN.read_text(encoding="utf-8"))
        expected_sha = dig(pin, "files", "templates/applications.yaml")
        if not isinstance(expected_sha, str) or hashlib.sha256(raw).hexdigest() != expected_sha:
            return False
        text = raw.decode("utf-8")
    else:
        text = pathlib.Path(apps_path).read_text(encoding="utf-8")
    return "allow-app-mcp-ingress" in text and "allow-entry-mcp-backend" in text


def layer_schema_supports_core_adapters(schema_path=None):
    path = LAYER_SCHEMA if schema_path is None else pathlib.Path(schema_path)
    schema = json.loads(path.read_text(encoding="utf-8"))
    return isinstance(dig(schema, "properties", "installation", "properties", "core", "properties", "adapters"), dict)


def layer_schema_supports_schema_pg_rds(schema_path=None):
    """True once the pinned workspace layer schema admits kind: schema-pg-rds (landing alongside NW-1 /
    nexus-workspaces#149 updates to charts/adapter, A9 admission policies, and ResourceQuota)."""
    path = LAYER_SCHEMA if schema_path is None else pathlib.Path(schema_path)
    schema = json.loads(path.read_text(encoding="utf-8"))
    declared_item = dig(schema, "$defs", "coreAdapterDeclared") or dig(
        schema, "properties", "installation", "properties", "core", "properties", "adapters", "properties", "declared", "items"
    )
    kind_enum = dig(declared_item, "properties", "kind", "enum")
    return isinstance(kind_enum, list) and "schema-pg-rds" in kind_enum


def layer_schema_supports_adapter_pgbouncer(schema_path=None):
    """True once the pinned workspace layer schema and A9 admission policy admit pgbouncer-enterprise in adapter-<name>."""
    path = LAYER_SCHEMA if schema_path is None else pathlib.Path(schema_path)
    schema = json.loads(path.read_text(encoding="utf-8"))
    declared_item = dig(schema, "$defs", "coreAdapterDeclared") or {}
    props = dig(declared_item, "properties") or {}
    return isinstance(props, dict) and ("usePgBouncer" in props or "pgbouncer" in props)


def layer_schema_supports_gateway_appproject(schema_path=None):
    """True once the pinned layer schema includes installation.budgets (landing alongside AppProject/workspace-gateway,
    which removes Secrets, Jobs, Services, and RBAC in core-gateway from AppProject/workspace-host)."""
    path = LAYER_SCHEMA if schema_path is None else pathlib.Path(schema_path)
    schema = json.loads(path.read_text(encoding="utf-8"))
    return isinstance(dig(schema, "properties", "installation", "properties", "budgets"), dict)


def layer_schema_supports_core_schedulers(schema_path=None):
    """True once the pinned layer schema defines installation.core.schedulers and installation.core.schedulerRuntime
    (landing alongside WS-ENT-3 / nexus-workspaces#150)."""
    path = LAYER_SCHEMA if schema_path is None else pathlib.Path(schema_path)
    schema = json.loads(path.read_text(encoding="utf-8"))
    core_props = dig(schema, "properties", "installation", "properties", "core", "properties")
    return isinstance(dig(core_props, "schedulers"), dict) and isinstance(dig(core_props, "schedulerRuntime"), dict)


def layer_schema_supports_scheduler_project_capabilities(schema_path=None):
    """True once the pinned layer schema defines coreScheduler.properties.{readBindings,projectCapabilities}."""
    path = LAYER_SCHEMA if schema_path is None else pathlib.Path(schema_path)
    schema = json.loads(path.read_text(encoding="utf-8"))
    sched_props = dig(schema, "$defs", "coreScheduler", "properties")
    return isinstance(dig(sched_props, "readBindings"), dict) and isinstance(dig(sched_props, "projectCapabilities"), dict)


def kernel_schema_supports_installation_authority(schema_path=None):
    """True once the pinned nexus-kernel values.schema.json defines top-level installationAuthority."""
    path = KERNEL_SCHEMA if schema_path is None else pathlib.Path(schema_path)
    schema = json.loads(path.read_text(encoding="utf-8"))
    return isinstance(dig(schema, "properties", "installationAuthority"), dict)


def kernel_contract_integrity_findings(schema_path=None, pin_path=None):
    """Verify pinned nexus-kernel values.schema.json matches PIN.json SHA-256 and never defines a partial or mismatched clock/generation contract."""
    s_path = KERNEL_SCHEMA if schema_path is None else pathlib.Path(schema_path)
    p_path = KERNEL_PIN if pin_path is None else pathlib.Path(pin_path)
    out = []
    raw_schema = s_path.read_bytes()
    pin = json.loads(p_path.read_text(encoding="utf-8"))
    expected_sha = dig(pin, "files", "values.schema.json")
    actual_sha = hashlib.sha256(raw_schema).hexdigest()
    if not isinstance(expected_sha, str) or actual_sha != expected_sha:
        out.append(
            f"kernel-contract: values.schema.json sha256 ({actual_sha}) does not match PIN.json ({expected_sha!r})"
        )
    schema = json.loads(raw_schema.decode("utf-8"))
    inst_props = dig(schema, "properties", "installation", "properties")
    has_typ_key = isinstance(inst_props, dict) and "typ" in inst_props
    has_clock_mode_key = isinstance(inst_props, dict) and "clockMode" in inst_props
    if has_typ_key != has_clock_mode_key:
        out.append(
            "kernel-contract: values.schema.json defines only one of installation.typ and installation.clockMode "
            "(partial N61 contract is refused fail-closed)"
        )
    elif has_typ_key and (not isinstance(inst_props["typ"], dict) or not isinstance(inst_props["clockMode"], dict)):
        out.append(
            "kernel-contract: values.schema.json installation.typ and installation.clockMode must be JSON Schema objects"
        )
    has_gen_key = isinstance(inst_props, dict) and "generation" in inst_props
    raw_gen_flag = pin.get("kernelGeneration")
    if "kernelGeneration" in pin and not isinstance(raw_gen_flag, bool):
        out.append(
            f"kernel-contract: PIN.json kernelGeneration must be a boolean when present (got {raw_gen_flag!r})"
        )
    pin_has_gen_flag = raw_gen_flag is True
    if pin_has_gen_flag != has_gen_key:
        out.append(
            "kernel-contract: PIN.json kernelGeneration flag and values.schema.json installation.generation disagree "
            "(both must be enabled together; refused fail-closed)"
        )
    elif has_gen_key and not isinstance(inst_props["generation"], dict):
        out.append(
            "kernel-contract: values.schema.json installation.generation must be a JSON Schema object"
        )
    auth_store_schema = dig(schema, "properties", "authorityStore")
    if auth_store_schema is not None:
        auth_props = dig(auth_store_schema, "properties") if isinstance(auth_store_schema, dict) else None
        if not isinstance(auth_props, dict):
            out.append(
                "kernel-contract: values.schema.json authorityStore must be a JSON Schema object with properties"
            )
        else:
            missing_or_bad = [
                k for k in AUTHORITY_STORE_SCHEMA_FIELDS if not isinstance(auth_props.get(k), dict)
            ]
            extra_fields = sorted(set(auth_props.keys()) - set(AUTHORITY_STORE_SCHEMA_FIELDS))
            if missing_or_bad or extra_fields:
                details = []
                if missing_or_bad:
                    details.append(f"missing/non-object fields: {', '.join(missing_or_bad)}")
                if extra_fields:
                    details.append(f"unpinned extra fields: {', '.join(extra_fields)}")
                out.append(
                    "kernel-contract: values.schema.json authorityStore contract mismatch "
                    f"({'; '.join(details)}; exact 9-field set required fail-closed)"
                )
    return out


AUTHORITY_STORE_PREFIX_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}(/[a-z0-9][a-z0-9._-]{0,31}){0,3}$")
AUTHORITY_STORE_RESERVED_ROOTS = ("tlog-tiles", "checkpoints")
AUTHORITY_STORE_SCHEMA_FIELDS = (
    "ledgerPrefix",
    "identityLinkPrefix",
    "dekBucket",
    "dekEndpoint",
    "dekRegion",
    "dekPrefix",
    "dekKmsKeyArn",
    "dekEncryptionContextPurpose",
    "dekEncryptionContextInstallation",
)


def kernel_schema_supports_authority_store(schema_path=None, pin_path=None):
    """True once the verified pinned nexus-kernel values.schema.json defines the exact 9 Store-2 authorityStore.* object fields (Issue #189)."""
    if kernel_contract_integrity_findings(schema_path=schema_path, pin_path=pin_path):
        return False
    path = KERNEL_SCHEMA if schema_path is None else pathlib.Path(schema_path)
    schema = json.loads(path.read_text(encoding="utf-8"))
    auth_props = dig(schema, "properties", "authorityStore", "properties")
    return (
        isinstance(auth_props, dict)
        and set(auth_props.keys()) == set(AUTHORITY_STORE_SCHEMA_FIELDS)
        and all(isinstance(auth_props.get(k), dict) for k in AUTHORITY_STORE_SCHEMA_FIELDS)
    )


def kernel_schema_supports_clock_mode(schema_path=None, pin_path=None):
    """True once the verified pinned nexus-kernel values.schema.json defines object schemas for both installation.typ and installation.clockMode (N61)."""
    if kernel_contract_integrity_findings(schema_path=schema_path, pin_path=pin_path):
        return False
    path = KERNEL_SCHEMA if schema_path is None else pathlib.Path(schema_path)
    schema = json.loads(path.read_text(encoding="utf-8"))
    inst_props = dig(schema, "properties", "installation", "properties")
    return isinstance(dig(inst_props, "typ"), dict) and isinstance(dig(inst_props, "clockMode"), dict)


def kernel_schema_supports_trust_keys(schema_path=None, pin_path=None):
    """True once the verified pinned nexus-kernel values.schema.json defines trustKeys (nexus-kernel >= 0.2.13, NC-0b).
    Also serves as the 0.2.13+ proxy for S3 PutObject x-amz-checksum-sha256 (landed together in d3129b5); split into a
    dedicated contract marker if upstream ever separates trustKeys from S3 Object Lock checksums."""
    if kernel_contract_integrity_findings(schema_path=schema_path, pin_path=pin_path):
        return False
    path = KERNEL_SCHEMA if schema_path is None else pathlib.Path(schema_path)
    schema = json.loads(path.read_text(encoding="utf-8"))
    tk = dig(schema, "properties", "trustKeys")
    return isinstance(tk, dict) and isinstance(dig(tk, "properties", "configMap"), dict)


def kernel_schema_supports_forge_oidc(schema_path=None, pin_path=None):
    """True once the verified pinned nexus-kernel values.schema.json defines forge.oidc.{clientId,scope,tokenEndpoint} (D-10)."""
    if kernel_contract_integrity_findings(schema_path=schema_path, pin_path=pin_path):
        return False
    path = KERNEL_SCHEMA if schema_path is None else pathlib.Path(schema_path)
    schema = json.loads(path.read_text(encoding="utf-8"))
    oidc_props = dig(schema, "properties", "forge", "properties", "oidc", "properties")
    return (
        isinstance(oidc_props, dict)
        and isinstance(oidc_props.get("clientId"), dict)
        and isinstance(oidc_props.get("scope"), dict)
        and isinstance(oidc_props.get("tokenEndpoint"), dict)
    )


def zentrale_supports_forge_oidc(values_path=None):
    """True once infra/zentrale/values.yaml pins Forgejo >= 17.0.1 AND explicitly sets forgejoOidcBearerSupported: true (D-10)."""
    path = ZENTRALE_VALUES if values_path is None else pathlib.Path(values_path)
    if not path.is_file():
        return False
    vals = parse_yaml(path.read_text(encoding="utf-8"))
    if not isinstance(vals, dict) or vals.get("forgejoOidcBearerSupported") is not True:
        return False
    image = dig(vals, "images", "forgejo")
    if not isinstance(image, str):
        return False
    m = re.search(r":([0-9]+)\.([0-9]+)\.([0-9]+)(?:[-@]|$)", image)
    if not m:
        return False
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) >= (17, 0, 1)


def kernel_pin_commit():
    return json.loads(KERNEL_PIN.read_text(encoding="utf-8"))["commit"]


def kernel_pin_version():
    return str(parse_yaml(KERNEL_CHART.read_text(encoding="utf-8"))["version"])


def kernel_pin_image_digest():
    return json.loads(KERNEL_PIN.read_text(encoding="utf-8"))["imageDigest"]


def adapter_supports_sync_bundles():
    return json.loads(KERNEL_PIN.read_text(encoding="utf-8")).get("adapterSyncBundles") is True


GENERATION_RE = re.compile(r"^gen-[0-9]{4}$")


def is_valid_generation(value):
    """True when value is a strict non-zero generation identifier ^gen-[0-9]{4}$ (gen-0001..gen-9999)."""
    return isinstance(value, str) and bool(GENERATION_RE.fullmatch(value)) and value != "gen-0000"


def kernel_supports_generation(schema_path=None, pin_path=None):
    """True once the verified pinned kernel-contract PIN.json sets kernelGeneration: true AND values.schema.json defines an object schema for installation.generation (Issue #175)."""
    if kernel_contract_integrity_findings(schema_path=schema_path, pin_path=pin_path):
        return False
    s_path = KERNEL_SCHEMA if schema_path is None else pathlib.Path(schema_path)
    p_path = KERNEL_PIN if pin_path is None else pathlib.Path(pin_path)
    pin = json.loads(p_path.read_text(encoding="utf-8"))
    schema = json.loads(s_path.read_text(encoding="utf-8"))
    inst_props = dig(schema, "properties", "installation", "properties")
    return pin.get("kernelGeneration") is True and isinstance(dig(inst_props, "generation"), dict)


# What the roots of the Zentrale (infra/datenbank, infra/zentrale/wurzel, infra/zentrale/keycloak) read from the manifest
# of an installation with a Zentrale (its input, spec.identity or spec.git): optional in the schema, required here, so a gap stops the lint, not the plan.
ZENTRALE_PFLICHT = [("datenbank",), ("eintritt", "identityHost"), ("eintritt", "domain"), ("identity", "realm"),
                    ("identity", "groupClaim"), ("identity", "groupScheme"), ("identity", "controllerClientId"),
                    ("git", "declarationRepo"), ("git", "statusContext"), ("workspaces", "labelPrefix"),
                    ("workspaces", "controller", "namespace"), ("workspaces", "controller", "serviceAccount"),
                    ("workspaces", "controller", "webhookSecretName")]

# What infra/installation reads from spec.workspaces when spec.git is set (passed through whole by infra/installation/terragrunt.hcl).
WORKSPACES_PFLICHT = [("workspaces", "modelTokensPerDay"), ("workspaces", "capacity"), ("workspaces", "catalogSources"),
                      ("workspaces", "sizes"), ("workspaces", "rings"), ("workspaces", "dataClasses"),
                      ("workspaces", "hostedModelClearance"), ("workspaces", "snapshots"), ("workspaces", "runtimesAllowed")]


def manifest_findings_of(doc, name, konto=None, zentrale=False, *, strict_dataclass_lattice=False):
    """Rules of one manifest the schema cannot express alone; konto is its parsed account file, if there is one; zentrale: the
    installation has infra/zentrale/eingabe/<name>; spec.identity or spec.git counts as a Zentrale as well."""
    out, spec = [], doc.get("spec", {})
    # spec.identity, spec.git, spec.core or spec.workspaces.connect means a Zentrale too: infra/datenbank, infra/zentrale/wurzel and infra/zentrale/keycloak read their sections.
    if zentrale or "identity" in spec or "git" in spec or "core" in spec or dig(spec, "workspaces", "connect") is not None:
        out += [f"{name}: spec.{'.'.join(k)} is required with a Zentrale (spec.identity, spec.git, spec.core, spec.workspaces.connect or infra/zentrale/eingabe/{name})"
                for k in ZENTRALE_PFLICHT if dig(spec, *k) is None]
    if "git" in spec or "core" in spec:
        out += [f"{name}: spec.{'.'.join(k)} is required with spec.git or spec.core (for infra/installation)"
                for k in WORKSPACES_PFLICHT if dig(spec, *k) is None]
    disposable = "wiederaufbauVon" in spec
    if disposable and "core" in spec:
        out.append(f"{name}: a disposable Cell (wiederaufbauVon) has no spec.core")
    if disposable and "nonprod" in spec:
        out.append(f"{name}: a disposable Cell (wiederaufbauVon) has no spec.nonprod")
    if disposable and "shopProvenance" in spec:
        out.append(f"{name}: a disposable Cell (wiederaufbauVon) has no spec.shopProvenance")
    if disposable and spec.get("betrieb") not in (None, "wach"):
        out.append(f"{name}: a disposable Cell (wiederaufbauVon) stays wach, as infra/cell/identity.tf requires")
    if disposable and ("namen" in spec or "registry" in spec):
        out.append(f"{name}: a disposable Cell (wiederaufbauVon) has no namen and no registry; it uses those of its owner")
    if disposable and "trustDomain" in spec:
        out.append(f"{name}: a disposable Cell (wiederaufbauVon) has no trustDomain; it keeps that of its owner")
    # The role of infra/external-secrets reads the master secret only of <installation>-zentrale and <installation>-zentrale-<minute>.
    endpunkt = dig(spec, "datenbank", "endpunkt")
    if isinstance(endpunkt, str) and not re.fullmatch(re.escape(f"{dig(doc, 'metadata', 'name')}-zentrale-") + "[0-9]{12}", endpunkt):
        out.append(f"{name}: spec.datenbank.endpunkt {endpunkt} is not named <installation>-zentrale-<YYYYMMDDHHMM>")
    # IAM's ? matches any character: <a>-zentrale-???????????? would also match the instance of an installation named
    # <a>-zentrale-<three characters>, so no installation name holds -zentrale-.
    if "-zentrale-" in str(dig(doc, "metadata", "name")):
        out.append(f"{name}: metadata.name holds -zentrale-, which another installation's database role could match")
    # The break-glass role is no deploy identity, and infra/cell admits only roles of the installation's account.
    role = dig(spec, "zugang", "breakGlassRole")
    if isinstance(role, str) and (role in (dig(spec, "zugang", "admins") or []) or f"::{spec.get('account')}:" not in role):
        out.append(f"{name}: spec.zugang.breakGlassRole is a role of account {spec.get('account')} and none of spec.zugang.admins")
    pool = dig(spec, "knoten", "steuerung") or {}
    if isinstance(pool.get("max"), int) and pool["max"] < pool.get("min", 1):
        out.append(f"{name}: spec.knoten.steuerung.max {pool['max']} is below min {pool.get('min', 1)}")
    if isinstance(spec.get("knoten"), dict) and "sandboxed" in spec["knoten"]:
        _, _, fam_findings = sandboxed_family_check(f"{name}: ", spec["knoten"]["sandboxed"], strict_types=False)
        out += fam_findings
    release, minor = dig(spec, "kubernetes", "nodeRelease"), dig(spec, "kubernetes", "minor")
    if isinstance(release, str) and not release.startswith(f"{minor}."):
        out.append(f"{name}: spec.kubernetes.nodeRelease {release} is no release of spec.kubernetes.minor {minor}")
    for field in ("namen", "registry", "trustDomain"):
        if not disposable and field not in spec:
            out.append(f"{name}: a permanent Cell names spec.{field}")
    try:
        datum(spec.get("lebensdauer"))
    except ValueError as error:
        if isinstance(spec.get("lebensdauer"), str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", spec["lebensdauer"]):
            out.append(f"{name}: {error}")
    registry = spec.get("registry")
    if isinstance(registry, dict) and (registry.get("account"), registry.get("region")) != (spec.get("account"), spec.get("region")):
        out.append(f"{name}: a registry in another account or region needs a digest-equal copy step, which is not built (spec 11)")
    # In an account other installations share, spiegel/* without a path of its own collides with theirs (docs/SPEC.md 4.9);
    # only an account file that says eigen admits an empty path.
    if isinstance(registry, dict) and registry.get("art") == "eigen" and not registry.get("pfad") and \
            dig(konto, "spec", "kontoObjekte") != "eigen":
        out.append(f"{name}: spec.registry.pfad is empty with art eigen in account {spec.get('account')}, whose account file does "
                   "not say kontoObjekte: eigen; name a path of its own, such as <installation>/")
    # The plans of infra/cell and infra/cell-addons refuse the same; this stops it before any plan.
    if isinstance(spec.get("netz"), dict) and spec["netz"].get("cni") == "eni":
        out.append(f"{name}: spec.netz.cni eni is not built: it needs infra/cell without the vpc-cni add-on, an IAM role for "
                   "the Cilium operator, the taint node.cilium.io/agent-not-ready and Cilium's ENI values (docs/SPEC.md 4.2)")
    db_cfg = spec.get("datenbank")
    if isinstance(db_cfg, dict):
        if spec.get("typ") == "prod" and db_cfg.get("multiAz") is False:
            out.append(f"{name}: spec.datenbank.multiAz: false is forbidden when spec.typ is 'prod'")
        gp3_iops = db_cfg.get("gp3Iops")
        speicher_gb = db_cfg.get("speicherGb")
        if isinstance(gp3_iops, int) and not isinstance(gp3_iops, bool):
            if gp3_iops < 12000 or gp3_iops > 64000:
                out.append(f"{name}: spec.datenbank.gp3Iops ({gp3_iops}) must be in 12000..64000 for AWS RDS gp3")
            if isinstance(speicher_gb, int) and not isinstance(speicher_gb, bool) and speicher_gb < 400:
                out.append(f"{name}: spec.datenbank.gp3Iops ({gp3_iops}) requires spec.datenbank.speicherGb >= 400 (got {speicher_gb})")
    host = dig(spec, "eintritt", "identityHost")
    if host is not None and host != IDENTITY_HOST:
        out.append(f"{name}: spec.eintritt.identityHost {host} is not {IDENTITY_HOST}; the CoreDNS rewrite that would resolve "
                   "another name inside the cluster is not built")
    argocd = spec.get("argocd")
    if isinstance(argocd, dict) and isinstance(argocd.get("reconciliationJitter"), str):
        timeout_raw = argocd.get("reconciliationTimeout", "60s")
        t_sec, j_sec = _duration_seconds(timeout_raw), _duration_seconds(argocd["reconciliationJitter"])
        if t_sec is not None and j_sec is not None and j_sec > t_sec:
            out.append(f"{name}: spec.argocd.reconciliationJitter ({argocd['reconciliationJitter']}) must not exceed "
                       f"reconciliationTimeout ({timeout_raw})")
    obs = spec.get("observability")
    if isinstance(obs, dict):
        receiver = obs.get("alertReceiver")
        target_port = obs.get("alertReceiverTargetPort")
        if isinstance(receiver, str):
            url_host = re.sub(r"^https?://", "", receiver).split("/", 1)[0].split(":", 1)[0]
            is_svc = url_host.endswith(".svc") or url_host.endswith(".svc.cluster.local")
            parts = url_host.split(".")
            valid_svc = (len(parts) == 3 and parts[2] == "svc") or (len(parts) == 5 and parts[2:] == ["svc", "cluster", "local"])
            if is_svc and not valid_svc:
                out.append(f"{name}: spec.observability.alertReceiver {receiver!r} must target <service>.<namespace>.svc or "
                           "<service>.<namespace>.svc.cluster.local")
            if is_svc and target_port is None:
                out.append(f"{name}: spec.observability.alertReceiverTargetPort is required when spec.observability.alertReceiver "
                           "targets an in-cluster *.svc Service")
            if not is_svc and target_port is not None:
                out.append(f"{name}: spec.observability.alertReceiverTargetPort is only valid when spec.observability.alertReceiver "
                           "targets an in-cluster *.svc Service")
        elif target_port is not None:
            out.append(f"{name}: spec.observability.alertReceiverTargetPort requires an in-cluster spec.observability.alertReceiver")
    app_domain, entry_domain = dig(spec, "eintritt", "appDomain"), dig(spec, "eintritt", "domain")
    if isinstance(app_domain, str):
        if not isinstance(entry_domain, str):
            out.append(f"{name}: spec.eintritt.appDomain requires spec.eintritt.domain")
        elif app_domain == entry_domain or app_domain.endswith(f".{entry_domain}") or entry_domain.endswith(f".{app_domain}"):
            # The layer's app-domain-overlaps-entry-domain: <stream>.<appDomain> would meet a Stream's API host or the connect page.
            out.append(f"{name}: spec.eintritt.appDomain {app_domain} must be neither spec.eintritt.domain nor a parent or child of it")
    mcp = dig(spec, "eintritt", "mcp")
    if isinstance(mcp, dict):
        if not layer_contract_supports_mcp_ingress():
            pin_commit = layer_contract_pin_commit()
            out.append(
                f"{name}: spec.eintritt.mcp is refused until the pinned layer boundary contract "
                f"(infra/host/chart/ci/layer-contract/PIN.json, commit {pin_commit}) renders "
                "allow-app-mcp-ingress and allow-entry-mcp-backend"
            )
        if not isinstance(app_domain, str):
            out.append(f"{name}: spec.eintritt.mcp requires spec.eintritt.appDomain")
        realm = dig(spec, "identity", "realm")
        if not isinstance(realm, str) or not realm:
            out.append(f"{name}: spec.eintritt.mcp requires spec.identity.realm")
        cache_dur = mcp.get("jwksCacheDuration", "5m")
        if isinstance(cache_dur, str):
            m_dur = re.fullmatch(r"(?:([1-9][0-9]{0,4})h)?(?:([1-9][0-9]{0,4})m)?(?:([1-9][0-9]{0,4})s)?", cache_dur)
            if not cache_dur or not m_dur:
                out.append(f"{name}: spec.eintritt.mcp.jwksCacheDuration ({cache_dur!r}) must match canonical non-empty ^([1-9][0-9]{{0,4}}h)?([1-9][0-9]{{0,4}}m)?([1-9][0-9]{{0,4}}s)?$")
            else:
                total_sec = (
                    int(m_dur.group(1) or 0) * 3600
                    + int(m_dur.group(2) or 0) * 60
                    + int(m_dur.group(3) or 0)
                )
                if total_sec < 300:
                    out.append(f"{name}: spec.eintritt.mcp.jwksCacheDuration ({cache_dur!r}) must be at least 5m (AgentgatewayPolicy CRD CEL)")
        id_streams = dig(spec, "identity", "streams") or []
        mcp_stream_entries = mcp.get("streams") or []
        all_mcp_names = {e.get("name") for e in mcp_stream_entries if isinstance(e, dict) and isinstance(e.get("name"), str)}
        seen_mcp = set()
        for idx_s, s_entry in enumerate(mcp_stream_entries):
            if not isinstance(s_entry, dict):
                continue
            s_name = s_entry.get("name")
            if not isinstance(s_name, str):
                continue
            s_ns = s_entry.get("namespace")
            if not isinstance(s_ns, str) or not s_ns or s_ns == "kube-system":
                out.append(f"{name}: spec.eintritt.mcp.streams[{idx_s}].namespace must be a valid DNS label other than kube-system")
            if s_name in seen_mcp:
                out.append(f"{name}: spec.eintritt.mcp.streams duplicates stream {s_name!r}")
            seen_mcp.add(s_name)
            if id_streams and s_name not in id_streams:
                out.append(f"{name}: spec.eintritt.mcp.streams[{idx_s}].name ({s_name!r}) is not declared in spec.identity.streams")
            mcp_label = f"{s_name}-mcp"
            if mcp_label in id_streams or mcp_label in all_mcp_names:
                out.append(f"{name}: spec.eintritt.mcp.streams[{idx_s}] host label {mcp_label!r} collides with Stream {mcp_label!r}")
            if isinstance(app_domain, str) and len(f"{mcp_label}.{app_domain}") > 253:
                out.append(f"{name}: spec.eintritt.mcp.streams[{idx_s}] hostname {mcp_label}.{app_domain} exceeds 253 characters")
        broker = mcp.get("intakeBroker")
        base_listeners = 1 + (1 if dig(spec, "workspaces", "connect") else 0) + (1 if app_domain else 0)
        per_stream_listeners = 2 if isinstance(broker, dict) else 1
        total_listeners = base_listeners + per_stream_listeners * len(mcp_stream_entries)
        if total_listeners > 64:
            max_streams = (64 - base_listeners) // per_stream_listeners
            out.append(
                f"{name}: Gateway/entry would render {total_listeners} listeners (exceeds Gateway API maxItems 64); "
                f"spec.eintritt.mcp.streams allows at most {max_streams} stream(s) with this configuration"
            )
        if isinstance(broker, dict):
            b_ns = broker.get("namespace")
            reserved_ns = {
                "agentgateway-system", "argocd", "cert-manager", "core", "core-gateway", "default",
                "external-secrets", "karpenter", "kata-system", "kosten", "kube-node-lease",
                "kube-public", "kube-system", "observability", "rule-store", "spire", "zentrale",
            }
            ctrl_ns = dig(spec, "workspaces", "controller", "namespace")
            if isinstance(b_ns, str):
                if b_ns in reserved_ns or b_ns == ctrl_ns or b_ns.startswith(("stream-", "adapter-", "scheduler-")):
                    out.append(f"{name}: spec.eintritt.mcp.intakeBroker.namespace ({b_ns!r}) must not target a reserved host, controller, stream-*, adapter-*, or scheduler-* namespace")
            pod_sel = broker.get("podSelector")
            if isinstance(pod_sel, dict):
                for k in pod_sel:
                    if not isinstance(k, str):
                        continue
                    parts = k.split("/")
                    if len(parts) == 2:
                        if not parts[0] or len(parts[0]) > 253 or not parts[1] or len(parts[1]) > 63:
                            out.append(f"{name}: spec.eintritt.mcp.intakeBroker.podSelector key {k!r} exceeds Kubernetes label prefix (<=253) or name (<=63) limit")
                    elif len(parts) == 1:
                        if not k or len(k) > 63:
                            out.append(f"{name}: spec.eintritt.mcp.intakeBroker.podSelector key {k!r} exceeds Kubernetes label name limit (<=63)")
                    else:
                        out.append(f"{name}: spec.eintritt.mcp.intakeBroker.podSelector key {k!r} must contain at most one '/'")
            b_spiffe = broker.get("spiffePath")
            if isinstance(b_spiffe, str):
                segs = b_spiffe.split("/")
                lower_first = segs[0].lower() if segs else ""
                core_spec = spec.get("core") if isinstance(spec.get("core"), dict) else {}
                kernel_path = str(core_spec.get("kernelPath") or "core/kernel").lower()
                ctrl_path = str(core_spec.get("controllerPath") or "core/workspace-controller").lower()
                reserved_exact = {"entry/gateway", "core/gateway", "core/gateway-internal", kernel_path, ctrl_path}
                trust_domain = spec.get("trustDomain")
                if any(s in ("", ".", "..") for s in segs):
                    out.append(f"{name}: spec.eintritt.mcp.intakeBroker.spiffePath ({b_spiffe!r}) must not contain empty or dot segments")
                elif lower_first in ("stream", "adapter", "scheduler"):
                    out.append(f"{name}: spec.eintritt.mcp.intakeBroker.spiffePath ({b_spiffe!r}) must not target reserved {lower_first}/ SPIFFE path (C9)")
                elif b_spiffe.lower() in reserved_exact:
                    out.append(f"{name}: spec.eintritt.mcp.intakeBroker.spiffePath ({b_spiffe!r}) must not target reserved platform SPIFFE path {b_spiffe.lower()!r}")
                elif not isinstance(trust_domain, str) or not trust_domain:
                    out.append(f"{name}: spec.eintritt.mcp.intakeBroker.spiffePath requires spec.trustDomain")
                elif len(f"spiffe://{trust_domain}/{b_spiffe}") > 256:
                    uri = f"spiffe://{trust_domain}/{b_spiffe}"
                    out.append(
                        f"{name}: spec.eintritt.mcp.intakeBroker.spiffePath renders SPIFFE URI {uri!r} of length {len(uri)} "
                        "(exceeds AgentgatewayPolicy verifySubjectAltNames maxLength 256)"
                    )
    ws = spec.get("workspaces")
    if isinstance(ws, dict):
        # git-token is reserved for the controller's Git API token Secret in controller.namespace (SPEC 4.8, U24 Option B).
        if dig(ws, "controller", "webhookSecretName") == "git-token":
            out.append(f"{name}: spec.workspaces.controller.webhookSecretName must not be git-token (reserved for the controller Git token Secret)")
        clearance, classes = ws.get("hostedModelClearance"), ws.get("dataClasses")
        if isinstance(clearance, str) and isinstance(classes, list) and clearance not in classes:
            out.append(f"{name}: spec.workspaces.hostedModelClearance {clearance!r} must be one of spec.workspaces.dataClasses")
        if isinstance(classes, list):
            german_present = [c for c in classes if isinstance(c, str) and c in GERMAN_DATA_CLASSES]
            if "confidential" in classes and german_present:
                # Named non-prod transition state for standing cells pending owner Go on the OD-NS-09 3-phase migration:
                # accepted only for the exact legacy 6-class list on typ != prod with hostedModelClearance == "normal"
                # unless --strict-dataclass-lattice is enforced; prod and every other mix fail closed immediately.
                is_legacy_transition = (
                    not strict_dataclass_lattice
                    and spec.get("typ") != "prod"
                    and tuple(classes) == LEGACY_TRANSITION_DATA_CLASSES
                    and clearance == "normal"
                )
                if not is_legacy_transition:
                    out.append(
                        f"{name}: spec.workspaces.dataClasses mixes English 'confidential' with German enterprise classes "
                        f"({', '.join(german_present)}); retire 'confidential' via the OD-NS-09 ordinal-safe migration onto "
                        f"{list(ENTERPRISE_DATA_CLASSES)}"
                    )
            elif german_present:
                enterprise_positions = [
                    (ENTERPRISE_DATA_CLASSES.index(c), c)
                    for c in classes
                    if isinstance(c, str) and c in ENTERPRISE_DATA_CLASSES
                ]
                if [pos for pos, _ in enterprise_positions] != sorted(pos for pos, _ in enterprise_positions):
                    out.append(
                        f"{name}: spec.workspaces.dataClasses German enterprise classes must preserve ascending "
                        f"OD-NS-09 ordinal order {list(ENTERPRISE_DATA_CLASSES)} (got {[c for _, c in enterprise_positions]})"
                    )
            elif "confidential" in classes:
                english_positions = [
                    (STANDALONE_ENGLISH_DATA_CLASSES.index(c), c)
                    for c in classes
                    if isinstance(c, str) and c in STANDALONE_ENGLISH_DATA_CLASSES
                ]
                if [pos for pos, _ in english_positions] != sorted(pos for pos, _ in english_positions):
                    out.append(
                        f"{name}: spec.workspaces.dataClasses English classes must preserve ascending "
                        f"ordinal order {list(STANDALONE_ENGLISH_DATA_CLASSES)} (got {[c for _, c in english_positions]})"
                    )
        runtimes = ws.get("runtimesAllowed")
        if isinstance(runtimes, list) and SANDBOXED_RUNTIME not in runtimes:
            out.append(
                f"{name}: spec.workspaces.runtimesAllowed must include {SANDBOXED_RUNTIME!r} "
                "(emitted as runtimes.sandboxed by infra/installation/main.tf)"
            )
        chart_commit = dig(ws, "installationChart", "commit")
        if isinstance(chart_commit, str) and re.fullmatch(r"[0-9a-f]{40}", chart_commit):
            pin_commit = layer_pin_commit()
            if chart_commit != pin_commit:
                out.append(f"{name}: spec.workspaces.installationChart.commit {chart_commit} does not match "
                           f"infra/installation/schema/PIN.json ({pin_commit})")
            # A6.1 pushes the layer's charts and image under <chart version>-<commit7>, so a changed chart never meets an
            # existing immutable tag; the controller image carries the installation chart's tag.
            chart_version = dig(ws, "installationChart", "version")
            if isinstance(chart_version, str) and not chart_version.endswith(f"-{pin_commit[:7]}"):
                out.append(f"{name}: spec.workspaces.installationChart.version {chart_version} must end with "
                           f"-{pin_commit[:7]}, the pinned commit A6.1 pushes it under")
            ctrl_tag = dig(ws, "controller", "image", "tag")
            if isinstance(ctrl_tag, str) and isinstance(chart_version, str) and ctrl_tag != chart_version:
                out.append(f"{name}: spec.workspaces.controller.image.tag {ctrl_tag} must equal "
                           f"spec.workspaces.installationChart.version {chart_version}")
        if ws.get("installationReady") is True:
            for req in (("workspaces", "installationChart"), ("workspaces", "controller", "image"), ("git", "declarationRepo")):
                if dig(spec, *req) is None:
                    out.append(f"{name}: spec.{'.'.join(req)} is required when spec.workspaces.installationReady is true")
        connect = ws.get("connect")
        if isinstance(connect, dict):
            c_id = connect.get("clientId")
            ctrl_cid = dig(spec, "identity", "controllerClientId")
            k_aud = dig(spec, "core", "kernelAudience")
            if isinstance(c_id, str):
                if c_id == "forgejo":
                    out.append(f"{name}: spec.workspaces.connect.clientId must not be reserved 'forgejo'")
                if isinstance(ctrl_cid, str) and c_id == ctrl_cid:
                    out.append(f"{name}: spec.workspaces.connect.clientId ({c_id!r}) must be distinct from spec.identity.controllerClientId")
                if isinstance(k_aud, str) and c_id == k_aud:
                    out.append(f"{name}: spec.workspaces.connect.clientId ({c_id!r}) must be distinct from spec.core.kernelAudience")
            c_secret = connect.get("credentialsSecretName", "workspace-connect-oauth2")
            wh_secret = dig(ws, "controller", "webhookSecretName")
            if isinstance(c_secret, str):
                if c_secret == "git-token":
                    out.append(f"{name}: spec.workspaces.connect.credentialsSecretName must not be reserved 'git-token'")
                if isinstance(wh_secret, str) and c_secret == wh_secret:
                    out.append(f"{name}: spec.workspaces.connect.credentialsSecretName ({c_secret!r}) must be distinct from spec.workspaces.controller.webhookSecretName")
            domain = dig(spec, "eintritt", "domain")
            streams = dig(spec, "identity", "streams") or []
            c_host = connect.get("hostname")
            if isinstance(c_host, str) and isinstance(domain, str):
                suffix = f".{domain}"
                label = c_host[:-len(suffix)] if c_host.endswith(suffix) else ""
                if not label or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label):
                    out.append(f"{name}: spec.workspaces.connect.hostname ({c_host!r}) must equal <dnsLabel>.{domain}")
                elif label in streams:
                    out.append(f"{name}: spec.workspaces.connect.hostname label {label!r} collides with spec.identity.streams")
            elif c_host is None and "connect" in streams:
                out.append(f"{name}: default connect hostname label 'connect' collides with spec.identity.streams; set spec.workspaces.connect.hostname")
            bcl_path = connect.get("backchannelLogoutPath")
            if "backchannelLogoutPath" in connect:
                if not isinstance(bcl_path, str) or len(bcl_path) > 256 or not BCL_PATH_RE.fullmatch(bcl_path):
                    out.append(
                        f"{name}: spec.workspaces.connect.backchannelLogoutPath ({bcl_path!r}) must be a clean "
                        "relative path (<= 256 chars, no scheme, host, traversal, query, or fragment)"
                    )
        budgets = ws.get("budgets")
        if isinstance(budgets, dict):
            spend_cm = budgets.get("spendConfigMap") if isinstance(budgets.get("spendConfigMap"), dict) else {}
            cm_ns = spend_cm.get("namespace", "kosten")
            cm_name = spend_cm.get("name", "workspace-epic-spend")
            if cm_ns == "kosten" and cm_name == "workspace-epic-spend" and "kosten" not in spec:
                out.append(
                    f"{name}: spec.workspaces.budgets targets default ConfigMap kosten/workspace-epic-spend, "
                    "which requires spec.kosten to populate mtd.json"
                )
        if "core" in spec:
            tok_day = ws.get("modelTokensPerDay")
            if isinstance(tok_day, int) and not isinstance(tok_day, bool) and tok_day > 4294967295:
                out.append(
                    f"{name}: spec.workspaces.modelTokensPerDay ({tok_day}) exceeds uint32 max 4294967295 "
                    "required by core gateway rateLimit descriptors"
                )
    if "unzugeordnet" in (dig(spec, "identity", "streams") or []):
        out.append(f"{name}: spec.identity.streams must not use reserved ledger sentinel 'unzugeordnet'")
    id_block = spec.get("identity")
    if isinstance(id_block, dict) and "forgejoBackchannelLogoutUrl" in id_block:
        fg_bcl = id_block.get("forgejoBackchannelLogoutUrl")
        if not isinstance(fg_bcl, str) or len(fg_bcl) > 256 or not FORGEJO_BCL_URL_RE.fullmatch(fg_bcl):
            out.append(
                f"{name}: spec.identity.forgejoBackchannelLogoutUrl ({fg_bcl!r}) must match "
                "https://forgejo.zentrale.svc.cluster.local:8444/<path> (<= 256 chars, no traversal, query, or fragment)"
            )
    inst_typ = spec.get("typ")
    datenklasse = spec.get("datenklasse")
    if "nonprod" in spec:
        nonprod = spec.get("nonprod")
        if inst_typ == "prod":
            out.append(f"{name}: spec.nonprod is forbidden when spec.typ is 'prod' (Issue #175)")
        elif inst_typ not in ("bau", "exp"):
            out.append(f"{name}: spec.nonprod requires spec.typ in ('bau', 'exp') (got {inst_typ!r})")
        if not isinstance(nonprod, dict):
            out.append(f"{name}: spec.nonprod must be a mapping")
        else:
            for np_key in nonprod:
                if np_key != "allowCellReset":
                    out.append(f"{name}: spec.nonprod contains unsupported key {np_key!r}")
            if "allowCellReset" in nonprod:
                allow_reset = nonprod["allowCellReset"]
                if not isinstance(allow_reset, bool):
                    out.append(f"{name}: spec.nonprod.allowCellReset must be a boolean")
                elif allow_reset is True:
                    if inst_typ == "prod":
                        out.append(f"{name}: spec.nonprod.allowCellReset: true is forbidden when spec.typ is 'prod' (Issue #175)")
                    if datenklasse != "synthetisch":
                        out.append(
                            f"{name}: spec.nonprod.allowCellReset: true requires spec.datenklasse: 'synthetisch' (got {datenklasse!r})"
                        )
    if "shopProvenance" in spec:
        sp = spec.get("shopProvenance")
        if not isinstance(sp, dict):
            out.append(f"{name}: spec.shopProvenance must be a mapping")
        else:
            for sp_key in sp:
                if sp_key not in SHOP_PROVENANCE_KEYS:
                    out.append(f"{name}: spec.shopProvenance contains unsupported key {sp_key!r}")
            booking_id = sp.get("bookingId")
            if not isinstance(booking_id, str) or not SHOP_PROVENANCE_BOOKING_ID_RE.fullmatch(booking_id):
                out.append(f"{name}: spec.shopProvenance.bookingId ({booking_id!r}) must match ^db-[0-9]{{6}}$")
            sku = sp.get("sku")
            if not isinstance(sku, str) or sku not in SHOP_PROVENANCE_SKU_SEAT_LIMITS:
                out.append(
                    f"{name}: spec.shopProvenance.sku ({sku!r}) must be one of {sorted(SHOP_PROVENANCE_SKU_SEAT_LIMITS)}"
                )
            seat_limit = sp.get("seatLimit")
            max_seats = SHOP_PROVENANCE_SKU_SEAT_LIMITS.get(sku, 500) if isinstance(sku, str) else 500
            if not isinstance(seat_limit, int) or isinstance(seat_limit, bool) or seat_limit < 1 or seat_limit > max_seats:
                out.append(
                    f"{name}: spec.shopProvenance.seatLimit ({seat_limit!r}) must be an integer in 1..{max_seats}"
                )
            lebensdauer_val = spec.get("lebensdauer")
            if sku == "dk-nexus-tenant-exp":
                if inst_typ != "exp":
                    out.append(f"{name}: spec.shopProvenance.sku 'dk-nexus-tenant-exp' requires spec.typ: 'exp' (got {inst_typ!r})")
                if datenklasse != "synthetisch":
                    out.append(
                        f"{name}: spec.shopProvenance.sku 'dk-nexus-tenant-exp' requires spec.datenklasse: 'synthetisch' (got {datenklasse!r})"
                    )
                try:
                    exp_end = datum(lebensdauer_val)
                except ValueError:
                    exp_end = None
                if exp_end is None:
                    out.append(
                        f"{name}: spec.shopProvenance.sku 'dk-nexus-tenant-exp' requires a finite calendar date in spec.lebensdauer (got {lebensdauer_val!r})"
                    )
                if "expPromotionHolds" in sp:
                    out.append(
                        f"{name}: spec.shopProvenance.expPromotionHolds is forbidden for sku 'dk-nexus-tenant-exp'"
                    )
            elif sku in ("dk-nexus-tenant-prod-s", "dk-nexus-tenant-prod-m"):
                if inst_typ != "prod":
                    out.append(f"{name}: spec.shopProvenance.sku {sku!r} requires spec.typ: 'prod' (got {inst_typ!r})")
                if lebensdauer_val != "dauerhaft":
                    out.append(
                        f"{name}: spec.shopProvenance.sku {sku!r} requires spec.lebensdauer: 'dauerhaft' (got {lebensdauer_val!r})"
                    )
                sp_core = spec.get("core")
                if "core" in spec and sp_core is not None and not isinstance(sp_core, dict):
                    out.append(f"{name}: spec.core must be a mapping when spec.shopProvenance is set")
                elif isinstance(sp_core, dict) and "simMode" in sp_core:
                    sp_sim = sp_core.get("simMode")
                    if sp_sim is not False:
                        out.append(
                            f"{name}: spec.shopProvenance.sku {sku!r} forbids spec.core.simMode={sp_sim!r} (C11: must be absent or false)"
                        )
                if "expPromotionHolds" in sp:
                    holds = sp.get("expPromotionHolds")
                    if not isinstance(holds, dict):
                        out.append(f"{name}: spec.shopProvenance.expPromotionHolds must be a mapping")
                    else:
                        for h_key in holds:
                            if h_key not in SHOP_PROVENANCE_HOLD_ROLES:
                                out.append(f"{name}: spec.shopProvenance.expPromotionHolds contains unsupported key {h_key!r}")
                        valid_hold_refs = []
                        for role in SHOP_PROVENANCE_HOLD_ROLES:
                            ref = holds.get(role)
                            if (
                                not isinstance(ref, str)
                                or not (1 <= len(ref) <= 128)
                                or not SHOP_PROVENANCE_HOLD_REF_RE.fullmatch(ref)
                            ):
                                out.append(
                                    f"{name}: spec.shopProvenance.expPromotionHolds.{role} must be a non-empty ASCII hold/decision ID (<= 128 chars, ^[A-Za-z0-9]+(?:[-._:/][A-Za-z0-9]+)*$)"
                                )
                            else:
                                valid_hold_refs.append(ref)
                                if role == "betriebsrat" and SHOP_PROVENANCE_BETRIEBSRAT_FORBIDDEN_RE.search(ref):
                                    out.append(
                                        f"{name}: spec.shopProvenance.expPromotionHolds.betriebsrat ({ref!r}) must not contain deemed-consent/deadline/timeout/auto-approval markers"
                                    )
                        if len(valid_hold_refs) == len(SHOP_PROVENANCE_HOLD_ROLES) and len({r.casefold() for r in valid_hold_refs}) != len(SHOP_PROVENANCE_HOLD_ROLES):
                            out.append(
                                f"{name}: spec.shopProvenance.expPromotionHolds must supply 4 case-insensitively distinct approval references"
                            )
    core = spec.get("core")
    if isinstance(core, dict):
        k_aud = core.get("kernelAudience")
        if isinstance(k_aud, str):
            if k_aud == "forgejo":
                out.append(f"{name}: spec.core.kernelAudience must not be reserved 'forgejo'")
            ctrl_cid = dig(spec, "identity", "controllerClientId")
            if isinstance(ctrl_cid, str) and k_aud == ctrl_cid:
                out.append(f"{name}: spec.core.kernelAudience ({k_aud!r}) must be distinct from spec.identity.controllerClientId")
        k_chart_commit = dig(core, "kernelChart", "commit")
        if isinstance(k_chart_commit, str) and re.fullmatch(r"[0-9a-f]{40}", k_chart_commit):
            pin_commit = kernel_pin_commit()
            if k_chart_commit != pin_commit:
                out.append(f"{name}: spec.core.kernelChart.commit {k_chart_commit} does not match "
                           f"infra/host/chart/ci/kernel-contract/PIN.json ({pin_commit})")
        k_chart_version = dig(core, "kernelChart", "version")
        if isinstance(k_chart_version, str):
            pin_version = kernel_pin_version()
            if k_chart_version != pin_version:
                out.append(f"{name}: spec.core.kernelChart.version {k_chart_version} does not match "
                           f"infra/host/chart/ci/kernel-contract/Chart.yaml.pinned ({pin_version})")
        k_img_tag = dig(core, "kernelImage", "tag")
        if isinstance(k_img_tag, str):
            want_img_tag = f"{kernel_pin_version()}-{kernel_pin_commit()[:7]}"
            if k_img_tag != want_img_tag:
                out.append(f"{name}: spec.core.kernelImage.tag {k_img_tag} does not match "
                           f"pinned kernel contract ({want_img_tag})")
        k_img_digest = dig(core, "kernelImage", "digest")
        if isinstance(k_img_digest, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", k_img_digest):
            pin_img_digest = kernel_pin_image_digest()
            if k_img_digest != pin_img_digest:
                out.append(f"{name}: spec.core.kernelImage.digest {k_img_digest} does not match "
                           f"infra/host/chart/ci/kernel-contract/PIN.json imageDigest ({pin_img_digest})")
        k_path = core.get("kernelPath")
        c_path = core.get("controllerPath")
        for field_name, sp_path in (("kernelPath", k_path), ("controllerPath", c_path)):
            if isinstance(sp_path, str):
                if sp_path == "stream" or sp_path.startswith("stream/"):
                    out.append(f"{name}: spec.core.{field_name} {sp_path!r} must not use reserved stream/ SPIFFE path")
                if sp_path == "adapter" or sp_path.startswith("adapter/"):
                    out.append(f"{name}: spec.core.{field_name} {sp_path!r} must not use reserved adapter/ SPIFFE path")
                if sp_path == "scheduler" or sp_path.startswith("scheduler/"):
                    out.append(f"{name}: spec.core.{field_name} {sp_path!r} must not use reserved scheduler/ SPIFFE path")
                if ".." in sp_path.split("/"):
                    out.append(f"{name}: spec.core.{field_name} {sp_path!r} must not contain '..' segments")
        if isinstance(k_path, str) and isinstance(c_path, str) and k_path == c_path:
            out.append(f"{name}: spec.core.kernelPath and spec.core.controllerPath must be distinct ({k_path!r})")
        uk = core.get("usageKinds")
        if isinstance(uk, dict):
            seen_uk = {}
            for kind_key in ("cpu", "memory", "storage", "ownNode"):
                entry = uk.get(kind_key)
                if isinstance(entry, dict) and isinstance(entry.get("name"), str):
                    u_name = entry["name"]
                    if u_name in ("wasm-fuel", "wasm-pages", "tokens"):
                        out.append(f"{name}: spec.core.usageKinds.{kind_key}.name must not use reserved {u_name!r}")
                    if u_name in seen_uk:
                        out.append(f"{name}: spec.core.usageKinds names must be distinct ({u_name!r} used by {seen_uk[u_name]} and {kind_key})")
                    seen_uk[u_name] = kind_key
        allow_staging_raw = core.get("allowStagingSyntheticKeys", False)
        allow_staging_synthetic = False
        if "allowStagingSyntheticKeys" in core and not isinstance(core["allowStagingSyntheticKeys"], bool):
            out.append(f"{name}: spec.core.allowStagingSyntheticKeys must be a boolean")
        elif allow_staging_raw is True:
            if inst_typ == "prod":
                out.append(f"{name}: spec.core.allowStagingSyntheticKeys: true is forbidden when spec.typ is 'prod' (Issue #136)")
            elif inst_typ not in ("bau", "exp"):
                out.append(f"{name}: spec.core.allowStagingSyntheticKeys: true requires spec.typ in ('bau', 'exp')")
            else:
                allow_staging_synthetic = True
        signer = core.get("signer")
        signer_kms = isinstance(signer, dict) and signer.get("kms") is True
        signer_endpoint = isinstance(signer, dict) and isinstance(signer.get("endpoint"), str)
        if inst_typ == "prod" and isinstance(signer, dict) and (signer_endpoint or not signer_kms):
            out.append(f"{name}: spec.core.signer refuses plain-HTTP stand-in endpoint when spec.typ is 'prod'; configure kms: true")
        if isinstance(signer, dict) and isinstance(signer.get("key"), str):
            s_kid = signer["key"]
            if not s_kid.lower().startswith("example") and SYNTHETIC_KEY_ID_RE.search(s_kid):
                out.append(f"{name}: spec.core.signer.key {s_kid!r} must not use a synthetic/test key identifier")
        key_list_doc = dig(core, "keyList", "list")
        key_list_digest = dig(core, "keyList", "digest")
        keys_by_id = {}
        seen_publics = {}
        rule_release_entries = []
        key_authority_entries = []
        out += [f"{name}: {f}" for f in layer_contract_key_authority_findings()]
        if isinstance(key_list_doc, dict) and isinstance(key_list_doc.get("keys"), list):
            if isinstance(key_list_digest, str):
                canonical = json.dumps(key_list_doc, sort_keys=True, separators=(",", ":")).encode("utf-8")
                expected_digest = "sha256:" + hashlib.sha256(canonical).hexdigest()
                if key_list_digest != expected_digest:
                    out.append(f"{name}: spec.core.keyList.digest ({key_list_digest}) does not match canonical JSON sha256 of spec.core.keyList.list ({expected_digest})")
            for idx, k in enumerate(key_list_doc["keys"]):
                if not isinstance(k, dict):
                    continue
                if "synthetic" in k and k["synthetic"] not in (False, None):
                    out.append(f"{name}: spec.core.keyList.list.keys[{idx}] must not set synthetic={k['synthetic']!r}")
                if k.get("scheme") != "ed25519":
                    out.append(f"{name}: spec.core.keyList.list.keys[{idx}].scheme must be 'ed25519'")
                kinds_val = k.get("kinds")
                if isinstance(kinds_val, list) and "witness" in kinds_val and len(kinds_val) > 1:
                    out.append(f"{name}: spec.core.keyList.list.keys[{idx}] mixes 'witness' with other kinds ({kinds_val!r})")
                is_key_authority = isinstance(kinds_val, list) and "key-authority" in kinds_val
                if is_key_authority and len(kinds_val) > 1:
                    out.append(f"{name}: spec.core.keyList.list.keys[{idx}] mixes 'key-authority' with other kinds ({kinds_val!r})")
                is_pure_rule_release = isinstance(kinds_val, list) and kinds_val == ["rule-release"]
                staging_exempt_entry = allow_staging_synthetic and is_pure_rule_release
                kid = k.get("id")
                is_dup_id = False
                if isinstance(kid, str):
                    if not staging_exempt_entry and not kid.lower().startswith("example") and SYNTHETIC_KEY_ID_RE.search(kid):
                        out.append(f"{name}: spec.core.keyList.list.keys[{idx}].id {kid!r} must not use a synthetic/test key identifier")
                    if kid in keys_by_id:
                        out.append(f"{name}: spec.core.keyList.list.keys[{idx}].id {kid!r} is duplicated")
                        is_dup_id = True
                    else:
                        keys_by_id[kid] = k
                pub = k.get("public")
                if isinstance(pub, str):
                    pub_low = pub.lower()
                    banned_pubs = CORE_BANNED_PUBLIC_KEY_FINGERPRINTS if staging_exempt_entry else BANNED_PUBLIC_KEY_FINGERPRINTS
                    if pub != pub_low and re.fullmatch(r"[0-9a-f]{64}", pub_low):
                        out.append(f"{name}: spec.core.keyList.list.keys[{idx}].public must be lowercase hex")
                    if pub_low in banned_pubs and pub_low != "0" * 64:
                        out.append(f"{name}: spec.core.keyList.list.keys[{idx}].public uses a denylisted synthetic/RFC 8032 test key")
                    elif not is_dup_id and re.fullmatch(r"[0-9a-f]{64}", pub_low):
                        if pub_low in seen_publics:
                            out.append(f"{name}: spec.core.keyList.list.keys[{idx}].public duplicates public key of {seen_publics[pub_low]!r}")
                        else:
                            seen_publics[pub_low] = kid or f"keys[{idx}]"
                owner_team = k.get("ownerTeam")
                if "ownerTeam" in k:
                    if not isinstance(owner_team, str) or not owner_team.strip() or owner_team != owner_team.strip() or not OWNER_TEAM_RE.fullmatch(owner_team):
                        out.append(f"{name}: spec.core.keyList.list.keys[{idx}].ownerTeam must be a non-empty trimmed string")
                    elif owner_team.lower().startswith("example") or SYNTHETIC_KEY_ID_RE.search(owner_team):
                        out.append(f"{name}: spec.core.keyList.list.keys[{idx}].ownerTeam {owner_team!r} must not use a synthetic/test team identifier")
                owner_role = k.get("ownerRole")
                has_owner_role = "ownerRole" in k
                if has_owner_role:
                    if not isinstance(owner_role, str) or not owner_role.strip() or owner_role != owner_role.strip() or not OWNER_TEAM_RE.fullmatch(owner_role):
                        out.append(f"{name}: spec.core.keyList.list.keys[{idx}].ownerRole must be a non-empty trimmed string")
                    elif owner_role.lower().startswith("example") or SYNTHETIC_KEY_ID_RE.search(owner_role):
                        out.append(f"{name}: spec.core.keyList.list.keys[{idx}].ownerRole {owner_role!r} must not use a synthetic/test role identifier")
                has_hw = "hardwareBacked" in k
                hw_val = k.get("hardwareBacked")
                if has_hw and not isinstance(hw_val, bool):
                    out.append(f"{name}: spec.core.keyList.list.keys[{idx}].hardwareBacked must be a boolean")
                if is_key_authority:
                    if not has_hw or hw_val is not True:
                        out.append(
                            f"{name}: spec.core.keyList.list.keys[{idx}] ('key-authority' key {kid or f'keys[{idx}]'!r}) "
                            "requires hardwareBacked: true"
                        )
                    key_authority_entries.append((idx, kid or f"keys[{idx}]", owner_team))
                else:
                    if has_hw:
                        out.append(f"{name}: spec.core.keyList.list.keys[{idx}].hardwareBacked is only permitted on 'key-authority' keys")
                    if has_owner_role:
                        out.append(f"{name}: spec.core.keyList.list.keys[{idx}].ownerRole is only permitted on 'key-authority' keys")
                t_from = None
                if isinstance(k.get("from"), str):
                    try:
                        t_from = _parse_rfc3339_z(k["from"])
                    except ValueError:
                        out.append(f"{name}: spec.core.keyList.list.keys[{idx}].from ({k['from']}) is not a valid calendar RFC 3339 timestamp")
                t_until = None
                if isinstance(k.get("until"), str):
                    try:
                        t_until = _parse_rfc3339_z(k["until"])
                    except ValueError:
                        out.append(f"{name}: spec.core.keyList.list.keys[{idx}].until ({k['until']}) is not a valid calendar RFC 3339 timestamp")
                if t_from is not None and t_until is not None and t_until <= t_from:
                    out.append(f"{name}: spec.core.keyList.list.keys[{idx}].until ({k['until']}) must be after from ({k['from']})")
                t_revoked = None
                if "revokedAfter" in k:
                    if not isinstance(k.get("revokedAfter"), str):
                        out.append(f"{name}: spec.core.keyList.list.keys[{idx}].revokedAfter must be a strict UTC RFC 3339 string with Z")
                    else:
                        try:
                            t_revoked = _parse_rfc3339_z(k["revokedAfter"])
                        except ValueError:
                            out.append(f"{name}: spec.core.keyList.list.keys[{idx}].revokedAfter ({k['revokedAfter']}) is not a valid calendar RFC 3339 timestamp")
                if t_from is not None and t_revoked is not None and t_revoked < t_from:
                    out.append(f"{name}: spec.core.keyList.list.keys[{idx}].revokedAfter ({k['revokedAfter']}) must be at or after from ({k['from']})")
                eff_end = t_until
                if t_revoked is not None and (eff_end is None or t_revoked < eff_end):
                    eff_end = t_revoked
                if isinstance(kinds_val, list) and "rule-release" in kinds_val:
                    if len(kinds_val) > 1:
                        out.append(f"{name}: spec.core.keyList.list.keys[{idx}] mixes 'rule-release' with other kinds ({kinds_val!r})")
                    rule_release_entries.append((idx, kid or f"keys[{idx}]", owner_team, t_from, eff_end))
            if len(rule_release_entries) >= 2 and not allow_staging_synthetic:
                rr_teams = {}
                for idx, kid, owner_team, t_from, eff_end in rule_release_entries:
                    if not isinstance(owner_team, str) or not owner_team.strip():
                        out.append(f"{name}: spec.core.keyList.list.keys[{idx}].ownerTeam is required on rule-release key {kid!r} when >= 2 rule-release keys are declared")
                        continue
                    norm_team = owner_team.strip().lower()
                    for prev_kid, prev_from, prev_end in rr_teams.get(norm_team, []):
                        overlaps = True
                        if prev_from is not None and eff_end is not None and eff_end <= prev_from:
                            overlaps = False
                        if t_from is not None and prev_end is not None and prev_end <= t_from:
                            overlaps = False
                        if overlaps:
                            out.append(
                                f"{name}: spec.core.keyList.list.keys[{idx}] ({kid!r}) shares ownerTeam {owner_team!r} "
                                f"with overlapping rule-release key {prev_kid!r} (distinct ownerTeam custody required)"
                            )
                    rr_teams.setdefault(norm_team, []).append((kid, t_from, eff_end))
                if rr_teams and len(rr_teams) < 2:
                    out.append(f"{name}: spec.core.keyList.list.keys rule-release quorum >= 2 requires at least 2 distinct ownerTeam values")
            if key_authority_entries:
                if not layer_supports_key_authority():
                    out.append(
                        f"{name}: spec.core.keyList 'key-authority' keys are refused until "
                        "infra/host/chart/ci/layer-contract/PIN.json sets controllerKeyAuthority: true "
                        "(requires KeyAuthority-aware workspace-controller; Issue #187)"
                    )
                ka_teams = {}
                for idx, kid, owner_team in key_authority_entries:
                    if not isinstance(owner_team, str) or not owner_team.strip() or owner_team != owner_team.strip() or not OWNER_TEAM_RE.fullmatch(owner_team):
                        if "ownerTeam" not in key_list_doc["keys"][idx]:
                            out.append(f"{name}: spec.core.keyList.list.keys[{idx}].ownerTeam is required on key-authority key {kid!r}")
                        continue
                    norm_team = owner_team.lower()
                    if norm_team in ka_teams:
                        prev_raw, prev_kid = ka_teams[norm_team]
                        if prev_raw != owner_team:
                            out.append(
                                f"{name}: spec.core.keyList.list.keys[{idx}] ({kid!r}) ownerTeam {owner_team!r} "
                                f"collides case-insensitively with {prev_kid!r} ({prev_raw!r}); use exact consistent spelling"
                            )
                    else:
                        ka_teams[norm_team] = (owner_team, kid)
                if len(ka_teams) < 2:
                    out.append(f"{name}: spec.core.keyList.list.keys key-authority quorum requires at least 2 distinct ownerTeam values")
        if signer_kms:
            s_kinds = signer.get("kinds", ["gate", "checkpoint", "report"])
            missing_kinds = [k for k in ("gate", "checkpoint", "report") if not isinstance(s_kinds, list) or k not in s_kinds]
            if missing_kinds:
                out.append(
                    f"{name}: spec.core.signer.kinds must include 'gate', 'checkpoint', and 'report' "
                    f"(missing: {', '.join(missing_kinds)})"
                )
            if isinstance(s_kinds, list):
                for forbidden_k in ("rule-release", "witness", "key-authority"):
                    if forbidden_k in s_kinds:
                        out.append(f"{name}: spec.core.signer.kinds must not include {forbidden_k!r}")
            s_from_raw = signer.get("from", "1970-01-01T00:00:00Z")
            t_from = None
            if isinstance(s_from_raw, str):
                try:
                    t_from = _parse_rfc3339_z(s_from_raw)
                except ValueError:
                    out.append(f"{name}: spec.core.signer.from ({s_from_raw}) is not a valid calendar RFC 3339 timestamp")
            t_until = None
            if isinstance(signer.get("until"), str):
                try:
                    t_until = _parse_rfc3339_z(signer["until"])
                except ValueError:
                    out.append(f"{name}: spec.core.signer.until ({signer['until']}) is not a valid calendar RFC 3339 timestamp")
            if t_from is not None and t_until is not None and t_until <= t_from:
                out.append(f"{name}: spec.core.signer.until ({signer['until']}) must be after from ({s_from_raw})")
            if isinstance(signer.get("key"), str) and signer["key"] in keys_by_id:
                out.append(
                    f"{name}: spec.core.keyList.list.keys duplicates KMS signer key {signer['key']!r} "
                    "(the active KMS key is injected automatically from infra/datenbank)"
                )
            if isinstance(key_list_doc, dict) and isinstance(key_list_doc.get("keys"), list) and len(key_list_doc["keys"]) + 1 > 64:
                out.append(f"{name}: merged spec.core.keyList plus KMS signer key exceeds 64 keys")
        elif signer_endpoint:
            if not (isinstance(key_list_doc, dict) and isinstance(key_list_doc.get("keys"), list)):
                out.append(f"{name}: spec.core.keyList is required when spec.core.signer.endpoint is set")
            elif isinstance(signer.get("key"), str):
                s_key = signer["key"]
                if s_key not in keys_by_id:
                    out.append(f"{name}: spec.core.signer.key {s_key!r} is not present in spec.core.keyList.list.keys")
                else:
                    s_kinds = keys_by_id[s_key].get("kinds")
                    missing_kinds = [k for k in ("gate", "checkpoint", "report") if not isinstance(s_kinds, list) or k not in s_kinds]
                    if missing_kinds:
                        out.append(
                            f"{name}: spec.core.signer.key {s_key!r} must include kinds 'gate', 'checkpoint', and 'report' "
                            f"in spec.core.keyList.list.keys (missing: {', '.join(missing_kinds)})"
                        )
                    for forbidden_k in ("witness", "key-authority"):
                        if isinstance(s_kinds, list) and forbidden_k in s_kinds:
                            out.append(
                                f"{name}: spec.core.signer.key {s_key!r} must not hold kind {forbidden_k!r} in spec.core.keyList.list.keys"
                            )
        publish = core.get("publish")
        out += [f"{name}: {f}" for f in kernel_contract_integrity_findings()]
        blob_retention = core.get("blobRetention", inst_typ == "prod")
        if "blobRetention" in core and not isinstance(core["blobRetention"], bool):
            out.append(f"{name}: spec.core.blobRetention must be a boolean")
        elif blob_retention is False and inst_typ == "prod":
            out.append(f"{name}: spec.core.blobRetention: false is forbidden when spec.typ is 'prod' (Issue #136)")
        if inst_typ == "prod" and core.get("kernelReady") is True and not kernel_schema_supports_trust_keys():
            out.append(
                f"{name}: spec.typ: prod with spec.core.kernelReady: true is refused until the pinned "
                "nexus-kernel sends x-amz-checksum-sha256 for S3 Object Lock default retention (Issue #136 / NC-0b)"
            )
        sim_mode = core.get("simMode", False)
        if "simMode" in core and not isinstance(core["simMode"], bool):
            out.append(f"{name}: spec.core.simMode must be a boolean")
        elif sim_mode is True:
            if inst_typ == "prod":
                out.append(f"{name}: spec.core.simMode: true is forbidden when spec.typ is 'prod' (C11)")
            elif inst_typ not in ("bau", "exp"):
                out.append(f"{name}: spec.core.simMode: true requires spec.typ in ('bau', 'exp')")
            elif not kernel_schema_supports_clock_mode():
                k_commit = kernel_pin_commit()
                k_ver = kernel_pin_version()
                out.append(
                    f"{name}: spec.core.simMode: true is refused until the pinned nexus-kernel schema "
                    f"(infra/host/chart/ci/kernel-contract/values.schema.json, chart {k_ver} @ {k_commit[:7]}) "
                    "defines installation.typ and installation.clockMode"
                )
        if "generation" in core:
            gen = core.get("generation")
            if not is_valid_generation(gen):
                out.append(
                    f"{name}: spec.core.generation ({gen!r}) must match ^gen-[0-9]{{4}}$ and must not be 'gen-0000'"
                )
            if inst_typ == "prod":
                out.append(f"{name}: spec.core.generation is forbidden when spec.typ is 'prod' (Issue #175)")
            elif inst_typ not in ("bau", "exp"):
                out.append(f"{name}: spec.core.generation requires spec.typ in ('bau', 'exp') (got {inst_typ!r})")
            if datenklasse != "synthetisch":
                out.append(
                    f"{name}: spec.core.generation requires spec.datenklasse: 'synthetisch' (got {datenklasse!r})"
                )
            if not kernel_supports_generation():
                k_commit = kernel_pin_commit()
                k_ver = kernel_pin_version()
                out.append(
                    f"{name}: spec.core.generation is refused until infra/host/chart/ci/kernel-contract/PIN.json "
                    f"sets kernelGeneration: true (pinned nexus-kernel {k_ver} @ {k_commit[:7]}; Issue #175)"
                )
        hmac_ver = core.get("subjectHmacKeyVersion", 1)
        if "subjectHmacPreviousKeyVersions" in core:
            prev_vers = core.get("subjectHmacPreviousKeyVersions")
            if not isinstance(prev_vers, list):
                out.append(f"{name}: spec.core.subjectHmacPreviousKeyVersions must be a list of unique integers")
            else:
                if len(prev_vers) > 16:
                    out.append(
                        f"{name}: spec.core.subjectHmacPreviousKeyVersions exceeds maximum 16 retained previous keys "
                        f"(got {len(prev_vers)})"
                    )
                seen_prev = set()
                for idx, pv in enumerate(prev_vers):
                    if type(pv) is not int or pv < 1 or pv > 9007199254740991:
                        out.append(
                            f"{name}: spec.core.subjectHmacPreviousKeyVersions[{idx}] ({pv!r}) must be an integer in 1..9007199254740991"
                        )
                        continue
                    if pv in seen_prev:
                        out.append(f"{name}: spec.core.subjectHmacPreviousKeyVersions duplicates version {pv}")
                    seen_prev.add(pv)
                    if type(hmac_ver) is int and pv >= hmac_ver:
                        out.append(
                            f"{name}: spec.core.subjectHmacPreviousKeyVersions[{idx}] ({pv}) must be strictly less than "
                            f"spec.core.subjectHmacKeyVersion ({hmac_ver})"
                        )
        forge_cfg = core.get("forge")
        if "forge" in core:
            if not isinstance(forge_cfg, dict):
                out.append(f"{name}: spec.core.forge must be a mapping")
            else:
                for fk in forge_cfg:
                    if fk != "oidc":
                        out.append(f"{name}: spec.core.forge contains unsupported key {fk!r}")
                f_oidc = forge_cfg.get("oidc")
                if "oidc" in forge_cfg:
                    if not isinstance(f_oidc, dict):
                        out.append(f"{name}: spec.core.forge.oidc must be a mapping")
                    else:
                        for ok in f_oidc:
                            if ok not in ("clientId", "scope", "audience", "tokenEndpoint"):
                                out.append(f"{name}: spec.core.forge.oidc contains unsupported key {ok!r}")
                        if not kernel_schema_supports_forge_oidc():
                            out.append(
                                f"{name}: spec.core.forge.oidc is refused until the pinned nexus-kernel schema "
                                "(infra/host/chart/ci/kernel-contract/values.schema.json) defines forge.oidc"
                            )
                        if not zentrale_supports_forge_oidc():
                            out.append(
                                f"{name}: spec.core.forge.oidc is refused until infra/zentrale/values.yaml pins "
                                "Forgejo >= 17.0.1 and sets forgejoOidcBearerSupported: true (Issue #188)"
                            )
                        f_cid = f_oidc.get("clientId")
                        ctrl_cid = dig(spec, "identity", "controllerClientId")
                        conn_cid = dig(spec, "workspaces", "connect", "clientId")
                        k_aud = core.get("kernelAudience")
                        normen_cfg = dig(spec, "components", "normen")
                        normen_aud = normen_cfg.get("audience", "nexus-normen-api") if isinstance(normen_cfg, dict) else None
                        if not isinstance(f_cid, str) or not f_cid or len(f_cid) > 128 or not FORGE_OIDC_CLIENT_ID_RE.fullmatch(f_cid):
                            out.append(f"{name}: spec.core.forge.oidc.clientId ({f_cid!r}) must match ^[A-Za-z0-9._-]{{1,128}}$")
                        else:
                            if f_cid.startswith("stream-"):
                                out.append(f"{name}: spec.core.forge.oidc.clientId ({f_cid!r}) must not start with 'stream-'")
                            if f_cid == "forgejo":
                                out.append(f"{name}: spec.core.forge.oidc.clientId must not be reserved 'forgejo'")
                            if isinstance(ctrl_cid, str) and f_cid == ctrl_cid:
                                out.append(f"{name}: spec.core.forge.oidc.clientId ({f_cid!r}) must be distinct from spec.identity.controllerClientId")
                            if isinstance(conn_cid, str) and f_cid == conn_cid:
                                out.append(f"{name}: spec.core.forge.oidc.clientId ({f_cid!r}) must be distinct from spec.workspaces.connect.clientId")
                            if isinstance(k_aud, str) and f_cid == k_aud:
                                out.append(f"{name}: spec.core.forge.oidc.clientId ({f_cid!r}) must be distinct from spec.core.kernelAudience")
                            if isinstance(normen_aud, str) and f_cid == normen_aud:
                                out.append(f"{name}: spec.core.forge.oidc.clientId ({f_cid!r}) must be distinct from spec.components.normen.audience")
                        has_scope = "scope" in f_oidc
                        has_aud = "audience" in f_oidc
                        if has_scope != has_aud:
                            out.append(
                                f"{name}: spec.core.forge.oidc.scope and spec.core.forge.oidc.audience must either both be set "
                                "or both be omitted (a scope without audience is unassigned on the Keycloak client)"
                            )
                        if has_scope:
                            f_scope = f_oidc.get("scope")
                            if not isinstance(f_scope, str) or not f_scope or len(f_scope) > 128 or not FORGE_OIDC_SINGLE_SCOPE_RE.fullmatch(f_scope):
                                out.append(
                                    f"{name}: spec.core.forge.oidc.scope ({f_scope!r}) must be a single scope token "
                                    "matching ^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$"
                                )
                            else:
                                f_scope_lower = f_scope.lower()
                                if f_scope_lower.startswith(("kc-admin-api", "realm-management")):
                                    out.append(f"{name}: spec.core.forge.oidc.scope must not request privileged scope {f_scope!r}")
                                elif f_scope_lower in FORGE_OIDC_RESERVED_SCOPES:
                                    out.append(
                                        f"{name}: spec.core.forge.oidc.scope ({f_scope!r}) must not shadow reserved Keycloak scope"
                                    )
                        if has_aud:
                            f_aud = f_oidc.get("audience")
                            if not isinstance(f_aud, str) or not f_aud or len(f_aud) > 256 or not FORGE_OIDC_AUDIENCE_RE.fullmatch(f_aud):
                                out.append(f"{name}: spec.core.forge.oidc.audience ({f_aud!r}) must be 1..=256 visible ASCII characters")
                        if "tokenEndpoint" in f_oidc:
                            f_te = f_oidc.get("tokenEndpoint")
                            realm_val = dig(spec, "identity", "realm")
                            expected_te = (
                                f"https://keycloak.zentrale.svc.cluster.local:8443/realms/{realm_val}/protocol/openid-connect/token"
                                if isinstance(realm_val, str) and realm_val
                                else None
                            )
                            if not isinstance(f_te, str) or (expected_te is not None and f_te != expected_te):
                                out.append(
                                    f"{name}: spec.core.forge.oidc.tokenEndpoint ({f_te!r}) must equal {expected_te!r} when set"
                                )
        auth_store = core.get("authorityStore")
        if "authorityStore" in core:
            if not isinstance(auth_store, dict):
                out.append(f"{name}: spec.core.authorityStore must be a mapping")
            else:
                for ak in auth_store:
                    if ak not in ("enabled", "ready", "ledgerPrefix", "identityLinkPrefix", "dekPrefix"):
                        out.append(f"{name}: spec.core.authorityStore contains unsupported key {ak!r}")
                a_enabled = auth_store.get("enabled")
                a_ready = auth_store.get("ready", False)
                if not isinstance(a_enabled, bool):
                    out.append(f"{name}: spec.core.authorityStore.enabled must be a boolean")
                if not isinstance(a_ready, bool):
                    out.append(f"{name}: spec.core.authorityStore.ready must be a boolean")
                if a_ready is True and a_enabled is not True:
                    out.append(f"{name}: spec.core.authorityStore.ready: true requires spec.core.authorityStore.enabled: true")
                if a_ready is True and core.get("kernelReady") is not True:
                    out.append(f"{name}: spec.core.authorityStore.ready: true requires spec.core.kernelReady: true")
                if a_ready is True and not kernel_schema_supports_authority_store():
                    out.append(
                        f"{name}: spec.core.authorityStore.ready: true is refused until the pinned nexus-kernel schema "
                        "(infra/host/chart/ci/kernel-contract/values.schema.json) defines authorityStore.*"
                    )
                if a_enabled is True and inst_typ == "prod" and core.get("blobRetention") is not True:
                    out.append(
                        f"{name}: spec.core.authorityStore.enabled: true on spec.typ: prod requires spec.core.blobRetention: true "
                        "(AccountLedger must stay WORM COMPLIANCE)"
                    )
                a_ledger = auth_store.get("ledgerPrefix", "epoche/befugnis")
                a_idlink = auth_store.get("identityLinkPrefix", "identity-links")
                a_dek = auth_store.get("dekPrefix", "subject-deks")
                valid_prefixes = {}
                for field_name, val in (
                    ("ledgerPrefix", a_ledger),
                    ("identityLinkPrefix", a_idlink),
                    ("dekPrefix", a_dek),
                ):
                    if not isinstance(val, str) or len(val) > 96 or not AUTHORITY_STORE_PREFIX_RE.fullmatch(val):
                        out.append(
                            f"{name}: spec.core.authorityStore.{field_name} ({val!r}) must be 1..=4 clean lowercase path segments (<= 96 chars)"
                        )
                    else:
                        root_seg = val.split("/", 1)[0]
                        if field_name in ("ledgerPrefix", "identityLinkPrefix") and root_seg in AUTHORITY_STORE_RESERVED_ROOTS:
                            out.append(
                                f"{name}: spec.core.authorityStore.{field_name} ({val!r}) must not collide with reserved kern_blobs root {root_seg!r}"
                            )
                        valid_prefixes[field_name] = val
                if "ledgerPrefix" in valid_prefixes and "identityLinkPrefix" in valid_prefixes:
                    lp = valid_prefixes["ledgerPrefix"]
                    ip = valid_prefixes["identityLinkPrefix"]
                    if lp == ip or f"{lp}/".startswith(f"{ip}/") or f"{ip}/".startswith(f"{lp}/"):
                        out.append(
                            f"{name}: spec.core.authorityStore.ledgerPrefix ({lp!r}) and identityLinkPrefix ({ip!r}) "
                            "must be strictly prefix-disjoint (crypto-shreddable IdentityLinkBlob vs clear AccountLedger)"
                        )
                if "dekPrefix" in valid_prefixes:
                    dp = valid_prefixes["dekPrefix"]
                    for other_name in ("ledgerPrefix", "identityLinkPrefix"):
                        if other_name in valid_prefixes:
                            op = valid_prefixes[other_name]
                            if dp == op or f"{dp}/".startswith(f"{op}/") or f"{op}/".startswith(f"{dp}/"):
                                out.append(
                                    f"{name}: spec.core.authorityStore.dekPrefix ({dp!r}) must be prefix-disjoint from {other_name} ({op!r})"
                                )
        td = spec.get("trustDomain")
        ctrl_spiffe = f"spiffe://{td}/{c_path}" if isinstance(td, str) and isinstance(c_path, str) else None
        kernel_spiffe = f"spiffe://{td}/{k_path}" if isinstance(td, str) and isinstance(k_path, str) else None
        stream_exact = f"spiffe://{td}/stream".lower() if isinstance(td, str) else None
        stream_prefix = f"spiffe://{td}/stream/".lower() if isinstance(td, str) else None
        stream_pattern = f"spiffe://{td}/stream/{{stream}}" if isinstance(td, str) else None
        sched_exact = f"spiffe://{td}/scheduler".lower() if isinstance(td, str) else None
        sched_prefix = f"spiffe://{td}/scheduler/".lower() if isinstance(td, str) else None
        adapter_exact = f"spiffe://{td}/adapter".lower() if isinstance(td, str) else None
        adapter_prefix = f"spiffe://{td}/adapter/".lower() if isinstance(td, str) else None
        seen_inst_calls = set()
        if isinstance(publish, dict):
            if publish.get("chain") == "installation":
                out.append(f"{name}: spec.core.publish.chain must not be reserved 'installation'")
            for idx, subj in enumerate(publish.get("subjects") or []):
                if not isinstance(subj, str):
                    continue
                subj_lower = subj.lower()
                if ctrl_spiffe is not None and subj == ctrl_spiffe:
                    out.append(f"{name}: spec.core.publish.subjects[{idx}] must not be the controller SPIFFE ID {ctrl_spiffe!r}")
                elif sched_exact is not None and (subj_lower == sched_exact or subj_lower.startswith(sched_prefix)):
                    out.append(f"{name}: spec.core.publish.subjects[{idx}] {subj!r} must not target a reserved scheduler SPIFFE ID")
                if "{stream}" in subj or (stream_exact is not None and subj_lower == stream_exact) or (stream_prefix is not None and subj_lower.startswith(stream_prefix)):
                    out.append(f"{name}: spec.core.publish.subjects[{idx}] {subj!r} must not bind a Stream")
                elif "{" in subj or "}" in subj:
                    out.append(f"{name}: spec.core.publish.subjects[{idx}] {subj!r} must not contain '{{' or '}}' placeholders")
                elif "*" in subj:
                    out.append(f"{name}: spec.core.publish.subjects[{idx}] {subj!r} must not contain '*' wildcards")
                seen_inst_calls.add((subj, "publish", "", "", ()))
        op_calls = core.get("operatorCalls")
        if isinstance(op_calls, list):
            for idx, entry in enumerate(op_calls):
                out += _validate_operator_call(
                    name, idx, entry, ctrl_spiffe, stream_prefix, stream_pattern, spec.get("factory"),
                    sched_exact=sched_exact, sched_prefix=sched_prefix,
                    kernel_spiffe=kernel_spiffe, td=td, inst_typ=inst_typ, sim_mode=sim_mode is True,
                    stream_exact=stream_exact, adapter_exact=adapter_exact, adapter_prefix=adapter_prefix,
                )
                if isinstance(entry, dict) and isinstance(entry.get("subject"), str) and isinstance(entry.get("call"), str):
                    raw_cap = entry.get("capability", "")
                    raw_obj = entry.get("objectType", "")
                    raw_tasks = entry.get("tasks")
                    if (
                        isinstance(raw_cap, str)
                        and isinstance(raw_obj, str)
                        and (raw_tasks is None or (isinstance(raw_tasks, list) and all(isinstance(t, str) for t in raw_tasks)))
                    ):
                        norm_key = (
                            entry["subject"],
                            entry["call"],
                            raw_cap,
                            raw_obj,
                            tuple(raw_tasks) if raw_tasks is not None else (),
                        )
                        if norm_key in seen_inst_calls:
                            out.append(f"{name}: spec.core.operatorCalls[{idx}] duplicates an existing installationCalls entry ({entry['subject']!r}, {entry['call']!r})")
                        seen_inst_calls.add(norm_key)
        gate = core.get("gate")
        if isinstance(gate, dict):
            gate_rules = gate.get("rules")
            gate_digest = gate.get("digest")
            if isinstance(gate_rules, dict):
                if isinstance(gate_digest, str):
                    expected_gate_digest = "sha256:" + hashlib.sha256(_canonical_json_bytes(gate_rules)).hexdigest()
                    if gate_digest != expected_gate_digest:
                        out.append(
                            f"{name}: spec.core.gate.digest ({gate_digest}) does not match canonical JSON sha256 "
                            f"of spec.core.gate.rules ({expected_gate_digest})"
                        )
                seen_rules = set()
                rule_list = gate_rules.get("rules")
                if isinstance(rule_list, list) and not rule_list:
                    out.append(f"{name}: spec.core.gate.rules.rules must be non-empty (empty rules fail open in kernel-core)")
                for idx, rule in enumerate(rule_list or []):
                    if not isinstance(rule, dict):
                        continue
                    r_name = rule.get("name")
                    if isinstance(r_name, str):
                        if len(r_name.encode("utf-8")) > 200:
                            out.append(f"{name}: spec.core.gate.rules.rules[{idx}].name exceeds 200 UTF-8 bytes")
                        if r_name in seen_rules:
                            out.append(f"{name}: spec.core.gate.rules.rules[{idx}].name {r_name!r} is duplicated")
                        seen_rules.add(r_name)
                    for cel_field in ("gilt", "regel"):
                        cel_val = rule.get(cel_field)
                        if isinstance(cel_val, str) and len(cel_val.encode("utf-8")) > 2048:
                            out.append(f"{name}: spec.core.gate.rules.rules[{idx}].{cel_field} exceeds 2048 UTF-8 bytes")
                req_map = gate_rules.get("required")
                if not isinstance(req_map, dict):
                    out.append(f"{name}: spec.core.gate.rules.required must require non-empty 'code' and 'authority' rules")
                else:
                    for req_kind in ("code", "authority"):
                        if not isinstance(req_map.get(req_kind), list) or not req_map.get(req_kind):
                            out.append(f"{name}: spec.core.gate.rules.required.{req_kind} must be non-empty")
                    for kind_name, r_names in req_map.items():
                        for idx, r_name in enumerate(r_names or []):
                            if isinstance(r_name, str):
                                if len(r_name.encode("utf-8")) > 200:
                                    out.append(f"{name}: spec.core.gate.rules.required.{kind_name}[{idx}] exceeds 200 UTF-8 bytes")
                                elif r_name not in seen_rules:
                                    out.append(f"{name}: spec.core.gate.rules.required.{kind_name}[{idx}] references unknown rule {r_name!r}")
                cls_map = gate_rules.get("classes")
                if isinstance(cls_map, dict):
                    for cls_key in cls_map:
                        if isinstance(cls_key, str) and any(ord(ch) >= 0xE000 for ch in cls_key):
                            out.append(f"{name}: spec.core.gate.rules.classes key {cls_key!r} contains a code point >= U+E000 (incompatible with UTF-8/UTF-16 canonical key ordering)")
                for cls_key, min_cls in D21_W2_GATE_CLASS_FLOORS:
                    got_cls = cls_map.get(cls_key) if isinstance(cls_map, dict) else None
                    if not isinstance(got_cls, int) or isinstance(got_cls, bool) or got_cls < min_cls:
                        out.append(
                            f"{name}: spec.core.gate.rules.classes[{cls_key!r}] must be >= {min_cls} (D21/W2 class floor)"
                        )
        if core.get("kernelReady") is True and not isinstance(signer, dict):
            out.append(f"{name}: spec.core.signer is required when spec.core.kernelReady is true")
        if dig(spec, "workspaces", "installationReady") is True:
            if signer_kms:
                if core.get("kernelReady") is not True:
                    out.append(
                        f"{name}: spec.core.kernelReady must be true when spec.workspaces.installationReady is true "
                        "with KMS signing (so ConfigMap/nexus-cell-key-list carries the declared KMS public key)"
                    )
            elif not (isinstance(key_list_doc, dict) and isinstance(key_list_doc.get("keys"), list)):
                out.append(
                    f"{name}: spec.core.keyList (or spec.core.signer.kms: true with spec.core.kernelReady: true) "
                    "is required when spec.workspaces.installationReady is true with spec.core"
                )
        if isinstance(signer, dict) and isinstance(signer.get("endpoint"), str):
            s_host = signer["endpoint"].rsplit(":", 1)[0]
            if s_host.endswith(".svc") or s_host.endswith(".svc.cluster.local"):
                s_parts = s_host.split(".")
                if not ((len(s_parts) == 3 and s_parts[2] == "svc") or (len(s_parts) == 5 and s_parts[2:] == ["svc", "cluster", "local"])):
                    out.append(f"{name}: spec.core.signer.endpoint {signer['endpoint']!r} must target <service>.<namespace>.svc[.cluster.local]")
        models = core.get("models")
        ctrl_ns = dig(spec, "workspaces", "controller", "namespace")
        if isinstance(models, dict):
            gateway_isolated = layer_schema_supports_gateway_appproject()
            model_secret_keys: dict[str, str] = {}
            for m_key in ("hosted", "selfHosted", "systemOne"):
                m_cfg = models.get(m_key)
                if not isinstance(m_cfg, dict):
                    continue
                m_host = m_cfg.get("host")
                in_cluster = False
                if isinstance(m_host, str):
                    canonical_host = (
                        len(m_host) <= 253
                        and bool(re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+", m_host))
                        and not re.search(r"(?:^|\.)[0-9]+$", m_host)
                    )
                    if not canonical_host:
                        out.append(
                            f"{name}: spec.core.models.{m_key}.host {m_host!r} must be a canonical lowercase RFC 1123 DNS hostname "
                            "(<= 253 chars, non-numeric TLD, no IPv4 literal, trailing dot, or whitespace)"
                        )
                    else:
                        m_parts = m_host.split(".")
                        if m_host.endswith((".svc", ".svc.cluster.local", ".cluster.local", ".local")):
                            in_cluster = True
                            if not ((len(m_parts) == 3 and m_parts[2] == "svc") or (len(m_parts) == 5 and m_parts[2:] == ["svc", "cluster", "local"])):
                                out.append(f"{name}: spec.core.models.{m_key}.host {m_host!r} must target <service>.<namespace>.svc[.cluster.local]")
                            else:
                                m_ns = m_parts[1]
                                if (
                                    m_ns in RESERVED_MODEL_NAMESPACES
                                    or (isinstance(ctrl_ns, str) and m_ns == ctrl_ns.lower())
                                    or m_ns.startswith(("stream-", "adapter-", "scheduler-"))
                                ):
                                    out.append(
                                        f"{name}: spec.core.models.{m_key}.host {m_host!r} must not target reserved host, "
                                        f"controller, stream, adapter, or scheduler namespace {m_ns!r}"
                                    )
                        elif len(m_parts) == 2:
                            short_ns = m_parts[1]
                            if (
                                short_ns in RESERVED_MODEL_NAMESPACES
                                or (isinstance(ctrl_ns, str) and short_ns == ctrl_ns.lower())
                                or short_ns.startswith(("stream-", "adapter-", "scheduler-"))
                            ):
                                out.append(
                                    f"{name}: spec.core.models.{m_key}.host {m_host!r} must not target reserved host, "
                                    f"controller, stream, adapter, or scheduler namespace {short_ns!r}"
                                )
                m_auth = m_cfg.get("auth")
                has_secret = isinstance(m_auth, dict) and bool(m_auth.get("secretName"))
                if has_secret and not gateway_isolated:
                    pin_commit = layer_pin_commit()
                    out.append(
                        f"{name}: spec.core.models.{m_key}.auth.secretName is refused until the pinned layer "
                        f"(infra/installation/schema/PIN.json, commit {pin_commit}) isolates core-gateway under "
                        "AppProject/workspace-gateway"
                    )
                if not in_cluster and m_cfg.get("tls") is False and has_secret:
                    out.append(f"{name}: spec.core.models.{m_key} refuses tls=false with auth.secretName on external host {m_host!r}")
                if has_secret:
                    s_name = m_auth.get("secretName")
                    s_key = m_auth.get("key") or "Authorization"
                    if isinstance(s_name, str) and isinstance(s_key, str):
                        prev_key = model_secret_keys.get(s_name)
                        if prev_key is not None and prev_key != s_key:
                            out.append(
                                f"{name}: spec.core.models reuses secretName {s_name!r} with conflicting keys ({prev_key!r} vs {s_key!r})"
                            )
                        else:
                            model_secret_keys[s_name] = s_key
                if m_key in ("hosted", "selfHosted") and "maxTokens" in m_cfg:
                    raw_formats = m_cfg.get("formats")
                    if raw_formats is None:
                        eff_formats = ["Completions"]
                    elif (
                        isinstance(raw_formats, list)
                        and raw_formats
                        and all(isinstance(f, str) and f in MODEL_API_FORMATS for f in raw_formats)
                    ):
                        eff_formats = raw_formats
                    else:
                        eff_formats = None
                    if eff_formats is not None:
                        fmt_set = set(eff_formats)
                        if "Responses" in fmt_set or "SystemOne" in fmt_set:
                            out.append(
                                f"{name}: spec.core.models.{m_key}.maxTokens cannot be combined with formats {eff_formats!r} "
                                "(max_tokens override applies only to Completions/Messages backends until live Responses/SystemOne "
                                "behavior is verified; omit maxTokens and rely on gateway day caps)"
                            )
        if ctrl_ns in ("core", "core-gateway", "rule-store"):
            out.append(f"{name}: spec.workspaces.controller.namespace {ctrl_ns!r} collides with reserved core namespaces")
        adapters = core.get("adapters")
        adapter_chart = core.get("adapterChart")
        has_adapters_slot = isinstance(adapter_chart, dict) or (isinstance(adapters, list) and len(adapters) > 0)
        if not layer_schema_supports_core_adapters():
            pin_commit = layer_pin_commit()
            if adapter_chart is not None:
                out.append(
                    f"{name}: spec.core.adapterChart is refused until the pinned layer schema "
                    f"(infra/installation/schema/installation.schema.json, commit {pin_commit}) defines installation.core.adapters"
                )
            if isinstance(adapters, list) and len(adapters) > 0:
                out.append(
                    f"{name}: spec.core.adapters is refused until the pinned layer schema "
                    f"(infra/installation/schema/installation.schema.json, commit {pin_commit}) defines installation.core.adapters"
                )
        if isinstance(adapters, list):
            if adapters and not isinstance(adapter_chart, dict):
                out.append(f"{name}: spec.core.adapterChart is required when spec.core.adapters is non-empty")
            declared_streams = set(s for s in (dig(spec, "identity", "streams") or []) if isinstance(s, str))
            seen_adapter_names = set()
            rds_adapters = []
            inst_name = dig(doc, "metadata", "name") or ""
            for idx, entry in enumerate(adapters):
                if not isinstance(entry, dict):
                    continue
                a_name = entry.get("name")
                a_kind = entry.get("kind")
                a_rds = entry.get("rds")
                if isinstance(a_name, str):
                    if a_name in seen_adapter_names:
                        out.append(f"{name}: spec.core.adapters[{idx}].name {a_name!r} is duplicated")
                    seen_adapter_names.add(a_name)
                    if a_name in RESERVED_HOST_NAMESPACES or (isinstance(ctrl_ns, str) and a_name == ctrl_ns):
                        out.append(f"{name}: spec.core.adapters[{idx}].name {a_name!r} collides with a reserved host namespace")
                    if a_name in declared_streams:
                        out.append(f"{name}: spec.core.adapters[{idx}].name {a_name!r} collides with Stream {a_name!r} in spec.identity.streams")
                if a_kind == "schema-pg-rds":
                    rds_adapters.append((idx, a_name))
                    if not layer_schema_supports_schema_pg_rds():
                        pin_commit = layer_pin_commit()
                        out.append(
                            f"{name}: spec.core.adapters[{idx}] kind 'schema-pg-rds' is refused until the pinned "
                            f"workspace layer schema (infra/installation/schema/installation.schema.json, commit {pin_commit}) "
                            "admits schema-pg-rds alongside NW-1 (charts/adapter, A9 admission policies, ResourceQuota)"
                        )
                    if not isinstance(a_rds, dict):
                        out.append(f"{name}: spec.core.adapters[{idx}].rds is required when kind is 'schema-pg-rds'")
                    else:
                        if a_rds.get("ready") is True and core.get("kernelReady") is not True:
                            out.append(
                                f"{name}: spec.core.adapters[{idx}].rds.ready requires spec.core.kernelReady: true"
                            )
                        cat_cm = a_rds.get("catalogConfigMap")
                        schema_cm = a_rds.get("schemaConfigMap")
                        if isinstance(cat_cm, str) and cat_cm and "catalogFile" not in a_rds:
                            if isinstance(schema_cm, str) and cat_cm == schema_cm:
                                out.append(
                                    f"{name}: spec.core.adapters[{idx}].rds.catalogConfigMap ({cat_cm!r}) "
                                    "must differ from rds.schemaConfigMap in directory sync-bundles mode"
                                )
                            if not adapter_supports_sync_bundles():
                                out.append(
                                    f"{name}: spec.core.adapters[{idx}].rds directory sync-bundles mode "
                                    "(catalogConfigMap without catalogFile) is refused until "
                                    "infra/host/chart/ci/kernel-contract/PIN.json pins a sync-bundles-capable "
                                    "schema-pg-adapter image (set rds.catalogFile explicitly for legacy single-file "
                                    "catalog-sync, or advance kernel-contract/PIN.json; Issue #174)"
                                )
                            else:
                                k_pin7 = kernel_pin_commit()[:7]
                                img_tag = dig(a_rds, "image", "tag")
                                if not (isinstance(img_tag, str) and img_tag.endswith(f"-{k_pin7}")):
                                    out.append(
                                        f"{name}: spec.core.adapters[{idx}].rds.image.tag ({img_tag!r}) must end "
                                        f"with '-{k_pin7}' (from kernel-contract/PIN.json) when using directory "
                                        "sync-bundles mode"
                                    )
                        mig_d = a_rds.get("migrationDeadlineSeconds", 240)
                        cat_d = a_rds.get("catalogSyncDeadlineSeconds", 240)
                        if (
                            isinstance(cat_cm, str)
                            and cat_cm
                            and isinstance(mig_d, int)
                            and not isinstance(mig_d, bool)
                            and isinstance(cat_d, int)
                            and not isinstance(cat_d, bool)
                            and mig_d + cat_d > 540
                        ):
                            out.append(
                                f"{name}: spec.core.adapters[{idx}].rds migrationDeadlineSeconds ({mig_d}) + "
                                f"catalogSyncDeadlineSeconds ({cat_d}) exceeds 540s budget inside Argo CD's 600s sync timeout"
                            )
                    if isinstance(a_name, str):
                        if len(f"adapter-{a_name}") > 40:
                            out.append(
                                f"{name}: spec.core.adapters[{idx}].name {a_name!r} exceeds 32 chars "
                                "(namespace adapter-<name> must be <= 40 chars for infra/external-secrets)"
                            )
                        if isinstance(inst_name, str) and len(f"{inst_name}-eso-adapter-{a_name}") > 64:
                            out.append(
                                f"{name}: spec.core.adapters[{idx}].name {a_name!r} produces ESO IAM role "
                                f"'{inst_name}-eso-adapter-{a_name}' exceeding AWS's 64-character limit"
                            )
                elif a_rds is not None:
                    out.append(f"{name}: spec.core.adapters[{idx}].rds is only allowed when kind is 'schema-pg-rds'")
            if len(rds_adapters) > 1:
                out.append(
                    f"{name}: spec.core.adapters declares {len(rds_adapters)} kind: schema-pg-rds entries; "
                    "at most one may target the shared RDS logical database enterprise"
                )
            if rds_adapters:
                if dig(spec, "workspaces", "installationReady") is not True:
                    out.append(
                        f"{name}: spec.core.adapters kind 'schema-pg-rds' requires "
                        "spec.workspaces.installationReady: true (Namespace/adapter-<name> is owned solely by "
                        "charts/adapter under Application/installation; defer kind: schema-pg-rds to Day-2 after Pass 2)"
                    )
                db_ver = dig(spec, "datenbank", "version")
                if isinstance(db_ver, str) and re.fullmatch(r"[0-9]+\.[0-9]+", db_ver) and int(db_ver.split(".", 1)[0]) < 18:
                    out.append(
                        f"{name}: spec.datenbank.version {db_ver!r} must be PostgreSQL 18 or newer when "
                        "spec.core.adapters declares kind: schema-pg-rds"
                    )
                if isinstance(adapter_chart, dict):
                    ac_ver = adapter_chart.get("version")
                    pin7 = layer_pin_commit()[:7]
                    if isinstance(ac_ver, str) and not re.fullmatch(
                        rf"(?:[1-9][0-9]*\.[0-9]+\.[0-9]+|0\.(?:[2-9]|[1-9][0-9]+)\.[0-9]+)-{re.escape(pin7)}",
                        ac_ver,
                    ):
                        out.append(
                            f"{name}: spec.core.adapterChart.version {ac_ver!r} must be >= 0.2.0 and end with "
                            f"-{pin7} when spec.core.adapters declares kind: schema-pg-rds"
                        )
        if has_adapters_slot and isinstance(gate, dict) and isinstance(gate.get("rules"), dict):
            cls_map = gate["rules"].get("classes")
            for cls_key, min_cls in W1_ADAPTER_GATE_CLASS_FLOORS:
                got_cls = cls_map.get(cls_key) if isinstance(cls_map, dict) else None
                if not isinstance(got_cls, int) or isinstance(got_cls, bool) or got_cls < min_cls:
                    out.append(
                        f"{name}: spec.core.gate.rules.classes[{cls_key!r}] must be >= {min_cls} "
                        "when W1 binding adapters (spec.core.adapters / spec.core.adapterChart) are enabled"
                    )
        schedulers = core.get("schedulers")
        scheduler_chart = core.get("schedulerChart")
        has_schedulers_slot = isinstance(scheduler_chart, dict) or (isinstance(schedulers, list) and len(schedulers) > 0)
        pin_commit = layer_pin_commit()
        if not layer_schema_supports_core_schedulers():
            if scheduler_chart is not None:
                out.append(
                    f"{name}: spec.core.schedulerChart is refused until the pinned layer schema "
                    f"(infra/installation/schema/installation.schema.json, commit {pin_commit}) defines "
                    "installation.core.schedulers and installation.core.schedulerRuntime"
                )
            if isinstance(schedulers, list) and len(schedulers) > 0:
                out.append(
                    f"{name}: spec.core.schedulers is refused until the pinned layer schema "
                    f"(infra/installation/schema/installation.schema.json, commit {pin_commit}) defines "
                    "installation.core.schedulers and installation.core.schedulerRuntime"
                )
        if isinstance(scheduler_chart, dict):
            sc_ver = scheduler_chart.get("version")
            if isinstance(sc_ver, str) and not sc_ver.endswith(f"-{pin_commit[:7]}"):
                out.append(
                    f"{name}: spec.core.schedulerChart.version {sc_ver!r} must end with "
                    f"-{pin_commit[:7]}, the pinned commit A6.1 pushes it under"
                )
        if isinstance(schedulers, list) and schedulers and isinstance(adapter_chart, dict):
            ac_ver = adapter_chart.get("version")
            if isinstance(ac_ver, str) and not ac_ver.endswith(f"-{pin_commit[:7]}"):
                out.append(
                    f"{name}: spec.core.adapterChart.version {ac_ver!r} must end with "
                    f"-{pin_commit[:7]} when spec.core.schedulers is non-empty so charts/adapter matches the pinned scheduler-aware layer commit"
                )
        declared_streams = set(s for s in (dig(spec, "identity", "streams") or []) if isinstance(s, str))
        declared_adapters_by_name = {
            a["name"]: a["port"]
            for a in (adapters if isinstance(adapters, list) else [])
            if isinstance(a, dict) and isinstance(a.get("name"), str) and isinstance(a.get("port"), int) and not isinstance(a.get("port"), bool)
        }
        if isinstance(schedulers, list):
            if schedulers and not isinstance(scheduler_chart, dict):
                out.append(f"{name}: spec.core.schedulerChart is required when spec.core.schedulers is non-empty")
            seen_scheduler_names = set()
            has_active_scheduler = False
            for idx, entry in enumerate(schedulers):
                if not isinstance(entry, dict):
                    continue
                s_name = entry.get("name")
                s_lifecycle = entry.get("lifecycle", "active")
                if s_lifecycle == "active":
                    has_active_scheduler = True
                if isinstance(s_name, str):
                    if s_name in seen_scheduler_names:
                        out.append(f"{name}: spec.core.schedulers[{idx}].name {s_name!r} is duplicated")
                    seen_scheduler_names.add(s_name)
                    if s_name in RESERVED_HOST_NAMESPACES or (isinstance(ctrl_ns, str) and s_name == ctrl_ns):
                        out.append(f"{name}: spec.core.schedulers[{idx}].name {s_name!r} collides with a reserved host namespace")
                    if s_name in declared_streams:
                        out.append(f"{name}: spec.core.schedulers[{idx}].name {s_name!r} collides with Stream {s_name!r} in spec.identity.streams")
                    if s_name in declared_adapters_by_name:
                        out.append(f"{name}: spec.core.schedulers[{idx}].name {s_name!r} collides with binding adapter {s_name!r} in spec.core.adapters")
                s_adapters = entry.get("adapters")
                if isinstance(s_adapters, list):
                    seen_sa_names = set()
                    for sa_idx, sa in enumerate(s_adapters):
                        if not isinstance(sa, dict):
                            continue
                        sa_name = sa.get("name")
                        sa_port = sa.get("port")
                        if isinstance(sa_name, str):
                            if sa_name in seen_sa_names:
                                out.append(f"{name}: spec.core.schedulers[{idx}].adapters[{sa_idx}].name {sa_name!r} is duplicated")
                            seen_sa_names.add(sa_name)
                            if sa_name not in declared_adapters_by_name:
                                out.append(
                                    f"{name}: spec.core.schedulers[{idx}].adapters[{sa_idx}] targets undeclared adapter "
                                    f"{sa_name!r} not in spec.core.adapters"
                                )
                            elif isinstance(sa_port, int) and not isinstance(sa_port, bool) and sa_port != declared_adapters_by_name[sa_name]:
                                out.append(
                                    f"{name}: spec.core.schedulers[{idx}].adapters[{sa_idx}] port {sa_port} mismatches "
                                    f"declared port {declared_adapters_by_name[sa_name]} for adapter {sa_name!r}"
                                )
            if has_active_scheduler and not kernel_schema_supports_installation_authority():
                k_commit = kernel_pin_commit()
                k_ver = kernel_pin_version()
                out.append(
                    f"{name}: active spec.core.schedulers is refused until the pinned nexus-kernel schema "
                    f"(infra/host/chart/ci/kernel-contract/values.schema.json, chart {k_ver} @ {k_commit[:7]}) "
                    "defines top-level installationAuthority"
                )
            has_sched_proj_or_read = any(
                isinstance(e, dict) and ("projectCapabilities" in e or "readBindings" in e)
                for e in schedulers
            )
            if has_sched_proj_or_read and not layer_schema_supports_scheduler_project_capabilities():
                out.append(
                    f"{name}: spec.core.schedulers[].{{readBindings,projectCapabilities}} is refused until the pinned layer schema "
                    f"(infra/installation/schema/installation.schema.json, commit {pin_commit}) defines "
                    "$defs.coreScheduler.properties.{readBindings,projectCapabilities}"
                )
        if has_schedulers_slot and isinstance(gate, dict) and isinstance(gate.get("rules"), dict):
            cls_map = gate["rules"].get("classes")
            for cls_key, min_cls in W3_SCHEDULER_GATE_CLASS_FLOORS:
                got_cls = cls_map.get(cls_key) if isinstance(cls_map, dict) else None
                if not isinstance(got_cls, int) or isinstance(got_cls, bool) or got_cls < min_cls:
                    out.append(
                        f"{name}: spec.core.gate.rules.classes[{cls_key!r}] must be >= {min_cls} "
                        "when non-stream schedulers (spec.core.schedulers / spec.core.schedulerChart) are enabled"
                    )
        # NC-2 (#137): kernel-node compute resources, PgBouncer pool sizing, adapter usePgBouncer, and ruleStore checks.
        k_res = core.get("resources")
        if isinstance(k_res, dict):
            req_cpu = _cpu_millicores(dig(k_res, "requests", "cpu") or "250m")
            lim_cpu = _cpu_millicores(dig(k_res, "limits", "cpu") or "2")
            req_mem = _memory_mib(dig(k_res, "requests", "memory") or "512Mi")
            lim_mem = _memory_mib(dig(k_res, "limits", "memory") or "1Gi")
            if lim_mem is not None and (lim_mem < 1024 or lim_mem > 2048):
                out.append(f"{name}: spec.core.resources.limits.memory must be between 1Gi (1024Mi) and 2Gi (2048Mi) (got {dig(k_res, 'limits', 'memory')!r})")
            if req_mem is not None and lim_mem is not None and req_mem > lim_mem:
                out.append(f"{name}: spec.core.resources.requests.memory ({dig(k_res, 'requests', 'memory')}) exceeds limits.memory ({dig(k_res, 'limits', 'memory') or '1Gi'})")
            if req_cpu is not None and lim_cpu is not None and req_cpu > lim_cpu:
                out.append(f"{name}: spec.core.resources.requests.cpu ({dig(k_res, 'requests', 'cpu')}) exceeds limits.cpu ({dig(k_res, 'limits', 'cpu') or '2'})")
        pgb = core.get("pgbouncer")
        pgb_enabled = isinstance(pgb, dict) and pgb.get("enabled") is True
        rule_store = core.get("ruleStore")
        adapter_pgb_supported = layer_schema_supports_adapter_pgbouncer()
        if isinstance(pgb, dict):
            min_p = pgb.get("minPoolSize", 0)
            def_p = pgb.get("defaultPoolSize", 16)
            max_db = pgb.get("maxDbConnections", 32)
            pgb_rep = pgb.get("replicas", 2)
            if isinstance(min_p, int) and isinstance(def_p, int) and min_p > def_p:
                out.append(f"{name}: spec.core.pgbouncer.minPoolSize ({min_p}) must not exceed defaultPoolSize ({def_p})")
            if isinstance(max_db, int) and isinstance(def_p, int) and max_db < def_p:
                out.append(f"{name}: spec.core.pgbouncer.maxDbConnections ({max_db}) must be >= defaultPoolSize ({def_p})")
            if pgb.get("journalSessionPool") is True and not pgb_enabled:
                out.append(f"{name}: spec.core.pgbouncer.journalSessionPool: true requires spec.core.pgbouncer.enabled: true")
            if pgb_enabled and isinstance(max_db, int) and isinstance(pgb_rep, int) and isinstance(min_p, int):
                active_pools = []
                if any(
                    isinstance(a, dict)
                    and a.get("kind") == "schema-pg-rds"
                    and isinstance(a.get("rds"), dict)
                    and a["rds"].get("usePgBouncer") is True
                    for a in (adapters if isinstance(adapters, list) else [])
                ) and adapter_pgb_supported:
                    active_pools.append(("pgbouncer-enterprise", 1))
                if isinstance(rule_store, dict):
                    active_pools.append(("pgbouncer-rule-store", 13))
                if pgb.get("journalSessionPool") is True:
                    active_pools.append(("pgbouncer-journal", 1))
                for pname, nusers in active_pools:
                    if min_p * nusers > max_db:
                        out.append(f"{name}: spec.core.pgbouncer {pname} minPoolSize ({min_p}) * {nusers} users exceeds maxDbConnections ({max_db})")
                db_klasse = dig(spec, "datenbank", "klasse")
                rds_max = RDS_CLASS_MAX_CONNECTIONS.get(db_klasse)
                if active_pools and rds_max is not None:
                    total_need = len(active_pools) * pgb_rep * max_db + 40
                    if total_need > rds_max:
                        out.append(
                            f"{name}: spec.core.pgbouncer backend cap ({len(active_pools)} pools * {pgb_rep} replicas * "
                            f"{max_db} maxDbConnections + 40 headroom = {total_need}) exceeds {db_klasse} max_connections (~{rds_max})"
                        )
        ent_wave1 = 0
        ent_wave2 = 0
        for idx, entry in enumerate(adapters if isinstance(adapters, list) else []):
            if isinstance(entry, dict) and entry.get("kind") == "schema-pg-rds":
                rds_cfg = entry.get("rds")
                if isinstance(rds_cfg, dict):
                    ent_wave1 = rds_cfg.get("migrationDeadlineSeconds", 240) if isinstance(rds_cfg.get("migrationDeadlineSeconds", 240), int) else 240
                    if rds_cfg.get("catalogConfigMap"):
                        ent_wave2 = rds_cfg.get("catalogSyncDeadlineSeconds", 240) if isinstance(rds_cfg.get("catalogSyncDeadlineSeconds", 240), int) else 240
                    if rds_cfg.get("usePgBouncer") is True:
                        if not pgb_enabled:
                            out.append(f"{name}: spec.core.adapters[{idx}].rds.usePgBouncer: true requires spec.core.pgbouncer.enabled: true")
                        elif not adapter_pgb_supported:
                            out.append(
                                f"{name}: spec.core.adapters[{idx}].rds.usePgBouncer: true is refused until the pinned "
                                "workspace-layer A9 admission policy admits pgbouncer-enterprise in adapter-<name> (Issue #137)"
                            )
        if isinstance(rule_store, dict):
            db_ver = dig(spec, "datenbank", "version")
            if isinstance(db_ver, str) and re.fullmatch(r"[0-9]+\.[0-9]+", db_ver):
                if int(db_ver.split(".", 1)[0]) < 18:
                    out.append(f"{name}: spec.core.ruleStore requires spec.datenbank.version >= 18 (got {db_ver!r})")
            if rule_store.get("ready") is True:
                if core.get("kernelReady") is not True:
                    out.append(f"{name}: spec.core.ruleStore.ready: true requires spec.core.kernelReady: true")
            rs_mig = rule_store.get("migrationDeadlineSeconds", 150)
            rs_aud = rule_store.get("auditDeadlineSeconds", 60)
            if isinstance(rs_mig, int) and isinstance(rs_aud, int):
                if (2 * rs_mig + rs_aud) > 540:
                    out.append(
                        f"{name}: spec.core.ruleStore 2*migrationDeadlineSeconds ({rs_mig}) + auditDeadlineSeconds ({rs_aud}) "
                        "exceeds 540s budget inside Argo CD's 600s sync timeout"
                    )
                combined_wave = max(ent_wave1, rs_mig) + max(ent_wave2, rs_mig) + rs_aud
                if combined_wave > 540:
                    out.append(
                        f"{name}: combined enterprise + ruleStore Sync hook wave budget ({combined_wave}s) "
                        "exceeds 540s budget inside Argo CD's 600s sync timeout"
                    )
        witness = core.get("witness")
        if isinstance(witness, dict):
            w_acct = witness.get("accountId")
            w_arn = witness.get("verifierRoleArn")
            w_allow_same = witness.get("allowSameAccountNonProd", False)
            if "allowSameAccountNonProd" in witness and not isinstance(witness["allowSameAccountNonProd"], bool):
                out.append(f"{name}: spec.core.witness.allowSameAccountNonProd must be a boolean")
            elif w_allow_same is True and inst_typ == "prod":
                out.append(f"{name}: spec.core.witness.allowSameAccountNonProd: true is forbidden when spec.typ is 'prod' (D17)")
            if isinstance(w_acct, str) and isinstance(w_arn, str):
                m_arn = re.fullmatch(r"arn:aws:iam::([0-9]{12}):role/[A-Za-z0-9+=,.@/_-]{1,512}", w_arn)
                if m_arn and m_arn.group(1) != w_acct:
                    out.append(
                        f"{name}: spec.core.witness.verifierRoleArn account ({m_arn.group(1)}) "
                        f"must match spec.core.witness.accountId ({w_acct})"
                    )
            if isinstance(w_acct, str) and isinstance(spec.get("account"), str) and w_acct == spec.get("account"):
                if not (inst_typ != "prod" and w_allow_same is True):
                    out.append(
                        f"{name}: spec.core.witness.accountId ({w_acct}) must be disjoint from spec.account "
                        "(D17 requires independent off-host witness account custody)"
                    )
    components = spec.get("components")
    if isinstance(components, dict):
        normen = components.get("normen")
        if isinstance(normen, dict):
            if not isinstance(core, dict):
                out.append(f"{name}: spec.components.normen requires spec.core")
            else:
                rs = core.get("ruleStore")
                pgb_c = core.get("pgbouncer")
                if not isinstance(rs, dict):
                    out.append(f"{name}: spec.components.normen requires spec.core.ruleStore")
                if not (isinstance(pgb_c, dict) and pgb_c.get("enabled") is True):
                    out.append(f"{name}: spec.components.normen requires spec.core.pgbouncer.enabled: true")
                if normen.get("ready") is True and not (isinstance(rs, dict) and rs.get("ready") is True):
                    out.append(f"{name}: spec.components.normen.ready: true requires spec.core.ruleStore.ready: true")
            n_aud = normen.get("audience", "nexus-normen-api")
            k_aud = core.get("kernelAudience") if isinstance(core, dict) else None
            ctrl_cid = dig(spec, "identity", "controllerClientId")
            conn_cid = dig(spec, "workspaces", "connect", "clientId")
            if isinstance(n_aud, str):
                if n_aud.startswith("stream-"):
                    out.append(f"{name}: spec.components.normen.audience ({n_aud!r}) must not start with 'stream-'")
                if n_aud == "forgejo":
                    out.append(f"{name}: spec.components.normen.audience ({n_aud!r}) must not be reserved 'forgejo'")
                if isinstance(ctrl_cid, str) and n_aud == ctrl_cid:
                    out.append(f"{name}: spec.components.normen.audience ({n_aud!r}) must be distinct from spec.identity.controllerClientId")
                if isinstance(conn_cid, str) and n_aud == conn_cid:
                    out.append(f"{name}: spec.components.normen.audience ({n_aud!r}) must be distinct from spec.workspaces.connect.clientId")
                if isinstance(k_aud, str) and n_aud == k_aud:
                    out.append(
                        f"{name}: spec.components.normen.audience ({n_aud!r}) must differ from "
                        f"spec.core.kernelAudience ({k_aud!r}) (D19)"
                    )
            n_up = normen.get("upstreamUrl")
            if isinstance(n_up, str):
                if ".svc.cluster.local" in n_up.lower():
                    out.append(
                        f"{name}: spec.components.normen.upstreamUrl ({n_up!r}) must not target host-only *.svc.cluster.local "
                        "(vCluster fallbackHostCluster is false; use https://normen-api.workspace.svc:8443 or an explicit routable origin)"
                    )
            n_stream = normen.get("stream")
            id_streams = dig(spec, "identity", "streams") or []
            if isinstance(n_stream, str) and isinstance(id_streams, list) and n_stream not in id_streams:
                out.append(f"{name}: spec.components.normen.stream ({n_stream!r}) is not declared in spec.identity.streams")
            n_rep = normen.get("replicas", 2)
            if isinstance(n_rep, int) and not isinstance(n_rep, bool) and inst_typ == "prod" and n_rep < 2:
                out.append(f"{name}: spec.components.normen.replicas ({n_rep}) must be >= 2 when spec.typ is 'prod'")
            act_ep = normen.get("activeEpoch", 1)
            ann_ep = normen.get("announcedReclassEpoch", 1)
            if (
                isinstance(act_ep, int)
                and not isinstance(act_ep, bool)
                and isinstance(ann_ep, int)
                and not isinstance(ann_ep, bool)
                and ann_ep < act_ep
            ):
                out.append(
                    f"{name}: spec.components.normen.announcedReclassEpoch ({ann_ep}) must be >= activeEpoch ({act_ep})"
                )
            td_str = spec.get("trustDomain") if isinstance(spec.get("trustDomain"), str) else ""
            for idx, sp in enumerate(normen.get("extraCallerSpiffePaths") or []):
                if isinstance(sp, str):
                    segs = sp.split("/")
                    low_segs = [seg.lower() for seg in segs]
                    if any(seg in ("", ".", "..") for seg in segs):
                        out.append(
                            f"{name}: spec.components.normen.extraCallerSpiffePaths[{idx}] ({sp!r}) must not contain dot or empty segments"
                        )
                    elif "stream" in low_segs:
                        out.append(
                            f"{name}: spec.components.normen.extraCallerSpiffePaths[{idx}] ({sp!r}) must not name a cross-Stream SPIFFE path (C9)"
                        )
                    elif sp == "ns/rule-store/sa/normen-api":
                        out.append(
                            f"{name}: spec.components.normen.extraCallerSpiffePaths[{idx}] ({sp!r}) must not name normen-api's own SPIFFE path"
                        )
                    elif td_str and len(f"spiffe://{td_str}/{sp}") > 256:
                        out.append(
                            f"{name}: spec.components.normen.extraCallerSpiffePaths[{idx}] ({sp!r}) produces a SPIFFE ID exceeding 256 characters"
                        )
            n_seed = normen.get("seed")
            if isinstance(n_seed, dict):
                c_cm = n_seed.get("corpusConfigMap")
                c_pvc = n_seed.get("corpusPvc")
                if c_cm and c_pvc:
                    out.append(
                        f"{name}: spec.components.normen.seed.corpusConfigMap and seed.corpusPvc are mutually exclusive"
                    )
                if n_seed.get("enabled") is True and not isinstance(dig(normen, "images", "intake"), dict):
                    out.append(f"{name}: spec.components.normen.seed.enabled: true requires spec.components.normen.images.intake")
                if n_seed.get("enabled") is True and not (c_cm or c_pvc):
                    out.append(
                        f"{name}: spec.components.normen.seed.enabled: true requires seed.corpusConfigMap or seed.corpusPvc"
                    )
                if n_seed.get("demoEntities") is True:
                    allow_synth = isinstance(core, dict) and core.get("allowStagingSyntheticKeys") is True
                    if inst_typ != "bau" or not allow_synth:
                        out.append(
                            f"{name}: spec.components.normen.seed.demoEntities: true requires spec.typ: bau and "
                            "spec.core.allowStagingSyntheticKeys: true (forbidden on exp and prod)"
                        )
                local_w = n_seed.get("allowLocalWitness") is True
                if local_w and inst_typ == "prod":
                    out.append(f"{name}: spec.components.normen.seed.allowLocalWitness: true is forbidden when spec.typ is 'prod'")
                rel_kid = n_seed.get("releaseKeyId", "key:normen-seed/rule-release-1")
                wit_kid = n_seed.get("witnessKeyId", "key:normen-seed/admission-witness-1")
                if n_seed.get("enabled") is True and local_w and rel_kid == wit_kid:
                    out.append(
                        f"{name}: spec.components.normen.seed.releaseKeyId and seed.witnessKeyId must be strictly disjoint"
                    )
                if n_seed.get("enabled") is True and not local_w:
                    if not n_seed.get("witnessAttestationsConfigMapName"):
                        out.append(
                            f"{name}: spec.components.normen.seed.enabled: true without seed.allowLocalWitness requires "
                            "spec.components.normen.seed.witnessAttestationsConfigMapName"
                        )
                prim_dir = n_seed.get("primaryCorpusDir")
                prim_sha = n_seed.get("primaryManifestSha256")
                base_file = n_seed.get("baselineContractsFile")
                if prim_dir is not None:
                    if not isinstance(prim_dir, str) or not re.fullmatch(r"/[A-Za-z0-9._/-]{1,255}", prim_dir) or re.search(r"(?:^|/)\.{1,2}(?:/|$)|//|/$", prim_dir):
                        out.append(
                            f"{name}: spec.components.normen.seed.primaryCorpusDir ({prim_dir!r}) must be a clean absolute POSIX path"
                        )
                    if inst_typ == "prod" and not prim_sha:
                        out.append(
                            f"{name}: spec.components.normen.seed.primaryCorpusDir requires spec.components.normen.seed.primaryManifestSha256 when spec.typ is 'prod'"
                        )
                if prim_sha is not None:
                    if not prim_dir:
                        out.append(
                            f"{name}: spec.components.normen.seed.primaryManifestSha256 requires spec.components.normen.seed.primaryCorpusDir"
                        )
                    if not isinstance(prim_sha, str) or not re.fullmatch(r"(?:sha256:)?[0-9a-f]{64}", prim_sha) or re.fullmatch(r"(?:sha256:)?0{64}", prim_sha):
                        out.append(
                            f"{name}: spec.components.normen.seed.primaryManifestSha256 ({prim_sha!r}) must be a non-zero 64-char lower-hex SHA-256 digest"
                        )
                if base_file is not None:
                    if inst_typ == "prod":
                        out.append(
                            f"{name}: spec.components.normen.seed.baselineContractsFile is unconditionally forbidden when spec.typ is 'prod'"
                        )
                    if not isinstance(base_file, str) or not re.fullmatch(r"/[A-Za-z0-9._/-]{1,255}", base_file) or re.search(r"(?:^|/)\.{1,2}(?:/|$)|//|/$", base_file):
                        out.append(
                            f"{name}: spec.components.normen.seed.baselineContractsFile ({base_file!r}) must be a clean absolute POSIX path"
                        )
            if "enterpriseBinding" in normen:
                n_eb = normen.get("enterpriseBinding")
                if not isinstance(n_eb, dict):
                    out.append(f"{name}: spec.components.normen.enterpriseBinding must be a mapping")
                else:
                    eb_cm = n_eb.get("configMapName")
                    if not isinstance(eb_cm, str) or not re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", eb_cm):
                        out.append(
                            f"{name}: spec.components.normen.enterpriseBinding.configMapName ({eb_cm!r}) must be a valid DNS-1123 ConfigMap name"
                        )
                    if "configMapKey" in n_eb:
                        eb_key = n_eb.get("configMapKey")
                        if not isinstance(eb_key, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", eb_key) or eb_key == "." or eb_key.startswith(".."):
                            out.append(
                                f"{name}: spec.components.normen.enterpriseBinding.configMapKey ({eb_key!r}) must be a safe ConfigMap key"
                            )
            if "authorityDirectory" in normen:
                n_ad = normen.get("authorityDirectory")
                if not isinstance(n_ad, dict):
                    out.append(f"{name}: spec.components.normen.authorityDirectory must be a mapping")
                else:
                    for ad_k in n_ad:
                        if ad_k not in ("enabled", "minEpoch", "cacheTtlSec", "forwardCallerBearer"):
                            out.append(f"{name}: spec.components.normen.authorityDirectory contains unsupported key {ad_k!r}")
                    if not isinstance(n_ad.get("enabled"), bool):
                        out.append(f"{name}: spec.components.normen.authorityDirectory.enabled must be a boolean")
                    if "minEpoch" in n_ad:
                        me = n_ad.get("minEpoch")
                        if isinstance(me, bool) or not isinstance(me, int) or me < 0 or me > 9007199254740991:
                            out.append(f"{name}: spec.components.normen.authorityDirectory.minEpoch must be an integer >= 0")
                    if "cacheTtlSec" in n_ad:
                        ct = n_ad.get("cacheTtlSec")
                        if isinstance(ct, bool) or not isinstance(ct, (int, float)) or ct < 0 or ct > 30:
                            out.append(f"{name}: spec.components.normen.authorityDirectory.cacheTtlSec must be a number in 0..30")
                    if "forwardCallerBearer" in n_ad and not isinstance(n_ad.get("forwardCallerBearer"), bool):
                        out.append(f"{name}: spec.components.normen.authorityDirectory.forwardCallerBearer must be a boolean")
            n_conn = normen.get("connectComponent")
            if isinstance(n_conn, dict):
                _secret_markers = (
                    "private key-----",
                    "client-key-data",
                    "client-certificate-data",
                    "client_secret",
                    "access_token",
                    "id_token",
                    "refresh_token",
                    "\ntoken:",
                    " token:",
                )
                for field in ("id", "label", "description", "category", "path"):
                    val = n_conn.get(field)
                    if isinstance(val, str):
                        low = val.lower()
                        has_jwt = bool(re.search(r"eyJ[A-Za-z0-9_-]*\.eyJ[A-Za-z0-9_-]*\.[A-Za-z0-9_-]+", val))
                        if low.startswith("token:") or any(m in low for m in _secret_markers) or has_jwt:
                            out.append(
                                f"{name}: spec.components.normen.connectComponent.{field} must not contain secret or token markers"
                            )
            n_intake = normen.get("intake")
            n_gov = normen.get("governance")
            in_enabled = isinstance(n_intake, dict) and n_intake.get("enabled") is True
            gov_enabled = isinstance(n_gov, dict) and n_gov.get("enabled") is True
            seed_enabled = isinstance(n_seed, dict) and n_seed.get("enabled") is True
            seed_pvc = n_seed.get("corpusPvc") if isinstance(n_seed, dict) else None
            in_pvc = n_intake.get("corpusPvc") if isinstance(n_intake, dict) else None
            g_pvc = n_gov.get("corpusPvc") if isinstance(n_gov, dict) else None
            if isinstance(n_intake, dict):
                in_cm = n_intake.get("corpusConfigMap")
                if in_cm and in_pvc:
                    out.append(
                        f"{name}: spec.components.normen.intake.corpusConfigMap and intake.corpusPvc are mutually exclusive"
                    )
                in_cport = n_intake.get("controlPort", 8444)
                in_uport = n_intake.get("uploadPort", 8445)
                if isinstance(in_cport, int) and isinstance(in_uport, int):
                    if in_cport == in_uport:
                        out.append(
                            f"{name}: spec.components.normen.intake.controlPort ({in_cport}) and uploadPort ({in_uport}) must be distinct"
                        )
                    if in_cport == 8081 or in_uport == 8081:
                        out.append(
                            f"{name}: spec.components.normen.intake ports must not collide with probePort 8081"
                        )
                if in_enabled:
                    if inst_typ != "bau":
                        out.append(
                            f"{name}: spec.components.normen.intake.enabled: true is currently restricted to spec.typ: bau (software AST signing)"
                        )
                    if not gov_enabled:
                        out.append(
                            f"{name}: spec.components.normen.intake.enabled: true requires spec.components.normen.governance.enabled: true"
                        )
                    if not isinstance(dig(normen, "images", "intake"), dict):
                        out.append(
                            f"{name}: spec.components.normen.intake.enabled: true requires spec.components.normen.images.intake"
                        )
                    if not dig(spec, "eintritt", "domain"):
                        out.append(
                            f"{name}: spec.components.normen.intake.enabled: true requires spec.eintritt.domain"
                        )
                    if not dig(spec, "eintritt", "appDomain"):
                        out.append(
                            f"{name}: spec.components.normen.intake.enabled: true requires spec.eintritt.appDomain"
                        )
                    in_max = n_intake.get("maxRequestBytes", 52428800)
                    if isinstance(in_max, int) and not isinstance(in_max, bool) and (in_max < 1 or in_max > 52428800):
                        out.append(
                            f"{name}: spec.components.normen.intake.maxRequestBytes ({in_max}) must be in 1..=52428800 (<= 50 MiB)"
                        )
            if isinstance(n_gov, dict):
                g_cm = n_gov.get("corpusConfigMap")
                if g_cm and g_pvc:
                    out.append(
                        f"{name}: spec.components.normen.governance.corpusConfigMap and governance.corpusPvc are mutually exclusive"
                    )
                if gov_enabled:
                    if inst_typ != "bau":
                        out.append(
                            f"{name}: spec.components.normen.governance.enabled: true is currently restricted to spec.typ: bau (software DSSE signing)"
                        )
                    if n_rep != 1:
                        out.append(
                            f"{name}: spec.components.normen.governance.enabled: true requires spec.components.normen.replicas: 1 (got {n_rep})"
                        )
                    if not (g_cm or g_pvc):
                        out.append(
                            f"{name}: spec.components.normen.governance.enabled: true requires explicit governance.corpusConfigMap or governance.corpusPvc"
                        )
                    if not n_gov.get("statePvc"):
                        out.append(
                            f"{name}: spec.components.normen.governance.enabled: true requires durable spec.components.normen.governance.statePvc"
                        )
                    mem_lim = n_gov.get("apiMemoryLimit", "1Gi")
                    if isinstance(mem_lim, str):
                        m_mem = re.fullmatch(r"([1-9][0-9]*)(Gi|Mi)", mem_lim)
                        mem_mi = (int(m_mem.group(1)) * 1024 if m_mem.group(2) == "Gi" else int(m_mem.group(1))) if m_mem else 0
                        if mem_mi < 1024:
                            out.append(
                                f"{name}: spec.components.normen.governance.apiMemoryLimit ({mem_lim!r}) must be >= 1Gi (1024Mi)"
                            )
                    g_fg = n_gov.get("forgejo")
                    if isinstance(g_fg, dict) and g_fg.get("enabled") is True:
                        fg_repo = g_fg.get("repo") or dig(spec, "git", "declarationRepo")
                        if not isinstance(fg_repo, str) or "/" not in fg_repo:
                            out.append(
                                f"{name}: spec.components.normen.governance.forgejo.enabled: true requires owner/repo via governance.forgejo.repo or spec.git.declarationRepo"
                            )
            if gov_enabled and in_enabled and g_pvc and g_pvc == in_pvc:
                out.append(f"{name}: spec.components.normen.governance.corpusPvc and intake.corpusPvc must not name the same RWO PVC ({g_pvc!r})")
            if gov_enabled and seed_enabled and g_pvc and g_pvc == seed_pvc:
                out.append(f"{name}: spec.components.normen.governance.corpusPvc and seed.corpusPvc must not name the same RWO PVC ({g_pvc!r})")
            if in_enabled and seed_enabled and in_pvc and in_pvc == seed_pvc:
                out.append(f"{name}: spec.components.normen.intake.corpusPvc and seed.corpusPvc must not name the same RWO PVC ({in_pvc!r})")
            g_state_pvc = n_gov.get("statePvc") if isinstance(n_gov, dict) else None
            if gov_enabled and g_state_pvc and (
                (g_pvc and g_state_pvc == g_pvc)
                or (in_enabled and in_pvc and g_state_pvc == in_pvc)
                or (seed_enabled and seed_pvc and g_state_pvc == seed_pvc)
            ):
                out.append(f"{name}: spec.components.normen.governance.statePvc ({g_state_pvc!r}) must be distinct from seed/intake/governance corpusPvc")
            if isinstance(n_gov, dict) and "proverTools" in n_gov:
                pt = n_gov.get("proverTools")
                if not isinstance(pt, dict):
                    out.append(f"{name}: spec.components.normen.governance.proverTools must be a mapping")
                else:
                    for pt_k in pt:
                        if pt_k not in ("pvcName", "mountPath", "kernelDir", "solverDir"):
                            out.append(f"{name}: spec.components.normen.governance.proverTools contains unsupported key {pt_k!r}")
                    pt_pvc = pt.get("pvcName")
                    if not isinstance(pt_pvc, str) or not re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", pt_pvc):
                        out.append(
                            f"{name}: spec.components.normen.governance.proverTools.pvcName ({pt_pvc!r}) must be a valid DNS-1123 PVC name"
                        )
                    pt_mount = pt.get("mountPath", "/opt/nexus-tools")
                    mount_ok = (
                        isinstance(pt_mount, str)
                        and bool(re.fullmatch(r"/opt/[A-Za-z0-9._/-]{1,195}", pt_mount))
                        and not re.search(r"(?:^|/)\.{1,2}(?:/|$)|//|/$|^/opt/(?:nexus-normen|normen-corpus)(?:/|$)", pt_mount)
                    )
                    if not mount_ok:
                        out.append(
                            f"{name}: spec.components.normen.governance.proverTools.mountPath ({pt_mount!r}) must be a clean absolute path under /opt that does not shadow /opt/nexus-normen or /opt/normen-corpus"
                        )
                    for dir_field, default_sub in (("kernelDir", "kernel"), ("solverDir", "solvers")):
                        if dir_field in pt:
                            d_val = pt.get(dir_field)
                        else:
                            d_val = f"{pt_mount}/{default_sub}" if mount_ok else None
                        if d_val is not None:
                            d_ok = (
                                isinstance(d_val, str)
                                and bool(re.fullmatch(r"/opt/[A-Za-z0-9._/-]{1,250}", d_val))
                                and not re.search(r"(?:^|/)\.{1,2}(?:/|$)|//|/$", d_val)
                                and (not mount_ok or d_val == pt_mount or d_val.startswith(pt_mount + "/"))
                            )
                            if not d_ok:
                                out.append(
                                    f"{name}: spec.components.normen.governance.proverTools.{dir_field} ({d_val!r}) must be a clean absolute path inside mountPath ({pt_mount!r})"
                                )
                    if gov_enabled and isinstance(pt_pvc, str) and (
                        (g_state_pvc and pt_pvc == g_state_pvc)
                        or (g_pvc and pt_pvc == g_pvc)
                        or (in_enabled and in_pvc and pt_pvc == in_pvc)
                        or (seed_enabled and seed_pvc and pt_pvc == seed_pvc)
                    ):
                        out.append(
                            f"{name}: spec.components.normen.governance.proverTools.pvcName ({pt_pvc!r}) must be distinct from seed/intake/governance corpusPvc and governance.statePvc"
                        )
            if isinstance(n_gov, dict) and "allowedHold4CallbackSpiffeIds" in n_gov:
                cb_list = n_gov.get("allowedHold4CallbackSpiffeIds")
                if not isinstance(cb_list, list) or len(cb_list) == 0 or len(cb_list) > 8:
                    out.append(
                        f"{name}: spec.components.normen.governance.allowedHold4CallbackSpiffeIds must be a non-empty list of 1..8 unique SPIFFE IDs"
                    )
                else:
                    general_callers = set()
                    if td_str and isinstance(n_stream, str):
                        general_callers.add(f"spiffe://{td_str}/stream/{n_stream}")
                    for sp in normen.get("extraCallerSpiffePaths") or []:
                        if td_str and isinstance(sp, str):
                            general_callers.add(f"spiffe://{td_str}/{sp}")
                    declared_adapters = {
                        a.get("name")
                        for a in (core.get("adapters") or [] if isinstance(core, dict) else [])
                        if isinstance(a, dict) and isinstance(a.get("name"), str)
                    }
                    active_schedulers = {
                        s.get("name")
                        for s in (core.get("schedulers") or [] if isinstance(core, dict) else [])
                        if isinstance(s, dict) and isinstance(s.get("name"), str) and s.get("lifecycle", "active") != "disabled"
                    }
                    k_path = core.get("kernelPath") if isinstance(core, dict) and isinstance(core.get("kernelPath"), str) else ""
                    expected_prefix = f"spiffe://{td_str}/" if td_str else ""
                    seen_cb = set()
                    for idx, sid in enumerate(cb_list):
                        if not isinstance(sid, str) or len(sid) > 256:
                            out.append(
                                f"{name}: spec.components.normen.governance.allowedHold4CallbackSpiffeIds[{idx}] must be a string <= 256 characters"
                            )
                            continue
                        if sid in seen_cb:
                            out.append(
                                f"{name}: spec.components.normen.governance.allowedHold4CallbackSpiffeIds[{idx}] ({sid!r}) is duplicated"
                            )
                            continue
                        seen_cb.add(sid)
                        if expected_prefix and not sid.startswith(expected_prefix):
                            out.append(
                                f"{name}: spec.components.normen.governance.allowedHold4CallbackSpiffeIds[{idx}] ({sid!r}) must match spec.trustDomain ({td_str!r})"
                            )
                            continue
                        cb_path = sid[len(expected_prefix):] if expected_prefix else ""
                        if (
                            not cb_path
                            or not re.fullmatch(r"[a-z0-9][a-z0-9._-]*(?:/[a-z0-9][a-z0-9._-]*)*", cb_path)
                            or re.search(r"(?:^|/)\.{1,2}(?:/|$)|//|/$", cb_path)
                        ):
                            out.append(
                                f"{name}: spec.components.normen.governance.allowedHold4CallbackSpiffeIds[{idx}] ({sid!r}) has an invalid SPIFFE path"
                            )
                            continue
                        if re.search(r"(?i)(?:^|/)stream(?:/|$)", cb_path):
                            out.append(
                                f"{name}: spec.components.normen.governance.allowedHold4CallbackSpiffeIds[{idx}] ({sid!r}) must not name a Stream SPIFFE identity (CRIT-14)"
                            )
                            continue
                        if sid in general_callers:
                            out.append(
                                f"{name}: spec.components.normen.governance.allowedHold4CallbackSpiffeIds[{idx}] ({sid!r}) must be strictly disjoint from general normen-api callers (CRIT-14)"
                            )
                            continue
                        if k_path and cb_path == k_path:
                            continue
                        if cb_path.startswith("adapter/"):
                            ad_name = cb_path[len("adapter/"):]
                            if "/" in ad_name or ad_name not in declared_adapters:
                                out.append(
                                    f"{name}: spec.components.normen.governance.allowedHold4CallbackSpiffeIds[{idx}] ({sid!r}) references undeclared adapter {ad_name!r}"
                                )
                            continue
                        if cb_path.startswith("scheduler/"):
                            sc_name = cb_path[len("scheduler/"):]
                            if "/" in sc_name or sc_name not in active_schedulers:
                                out.append(
                                    f"{name}: spec.components.normen.governance.allowedHold4CallbackSpiffeIds[{idx}] ({sid!r}) references undeclared or disabled scheduler {sc_name!r}"
                                )
                            continue
                        m_ns = re.fullmatch(r"ns/([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)/sa/([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)", cb_path)
                        if m_ns:
                            cb_ns, _cb_sa = m_ns.group(1), m_ns.group(2)
                            ctrl_ns_val = dig(spec, "workspaces", "controller", "namespace")
                            if cb_ns.startswith("stream-"):
                                out.append(
                                    f"{name}: spec.components.normen.governance.allowedHold4CallbackSpiffeIds[{idx}] ({sid!r}) must not target Stream namespace {cb_ns!r} (CRIT-14)"
                                )
                            elif cb_ns.startswith("adapter-"):
                                out.append(
                                    f"{name}: spec.components.normen.governance.allowedHold4CallbackSpiffeIds[{idx}] ({sid!r}) must use adapter/<name> instead of ns/{cb_ns}/sa/... for adapter identities"
                                )
                            elif cb_ns.startswith("scheduler-"):
                                out.append(
                                    f"{name}: spec.components.normen.governance.allowedHold4CallbackSpiffeIds[{idx}] ({sid!r}) must use scheduler/<name> instead of ns/{cb_ns}/sa/... for scheduler identities"
                                )
                            elif cb_ns in RESERVED_MODEL_NAMESPACES or (isinstance(ctrl_ns_val, str) and cb_ns == ctrl_ns_val):
                                out.append(
                                    f"{name}: spec.components.normen.governance.allowedHold4CallbackSpiffeIds[{idx}] ({sid!r}) must not target reserved host namespace {cb_ns!r} (use spec.core.kernelPath for the kernel)"
                                )
                            continue
                        out.append(
                            f"{name}: spec.components.normen.governance.allowedHold4CallbackSpiffeIds[{idx}] ({sid!r}) must name spec.core.kernelPath, adapter/<declared>, scheduler/<declared-active>, or dedicated ns/<ns>/sa/<sa>"
                        )
    kosten = spec.get("kosten")
    if isinstance(kosten, dict):
        target_ccy = kosten.get("waehrung", "USD")
        fx_raw = kosten.get("wechselkurs")
        fx_list = [fx_raw] if isinstance(fx_raw, dict) else (fx_raw if isinstance(fx_raw, list) else [])
        fx_pair = None
        seen_fx_dates = set()
        for idx, fx in enumerate(fx_list):
            if not isinstance(fx, dict):
                continue
            von, nach = fx.get("von"), fx.get("nach")
            if isinstance(von, str) and isinstance(nach, str):
                if von == nach:
                    out.append(f"{name}: spec.kosten.wechselkurs.von and nach must differ ({von!r})")
                if fx_pair is None:
                    fx_pair = (von, nach)
                elif (von, nach) != fx_pair:
                    out.append(f"{name}: spec.kosten.wechselkurs[{idx}] currency pair {(von, nach)} differs from {fx_pair}")
            fx_date = fx.get("datum")
            if isinstance(fx_date, str):
                try:
                    _parse_calendar_date(fx_date)
                except ValueError:
                    out.append(f"{name}: spec.kosten.wechselkurs.datum ({fx_date!r}) is not a valid calendar date")
                if fx_date in seen_fx_dates:
                    out.append(f"{name}: spec.kosten.wechselkurs duplicates effective date {fx_date!r}")
                seen_fx_dates.add(fx_date)
        preise = kosten.get("preise")
        if isinstance(preise, dict):
            price_ccy = preise.get("waehrung")
            if isinstance(price_ccy, str) and isinstance(target_ccy, str) and price_ccy != target_ccy:
                if fx_pair != (price_ccy, target_ccy):
                    out.append(
                        f"{name}: spec.kosten.preise.waehrung ({price_ccy}) differs from spec.kosten.waehrung ({target_ccy}) "
                        f"without matching spec.kosten.wechselkurs (von: {price_ccy}, nach: {target_ccy})"
                    )
            modelle = preise.get("modelle")
            if isinstance(modelle, dict):
                for m_name, m_raw in modelle.items():
                    m_entries = [m_raw] if isinstance(m_raw, dict) else (m_raw if isinstance(m_raw, list) else [])
                    seen_m_dates = set()
                    for m_entry in m_entries:
                        if isinstance(m_entry, dict) and isinstance(m_entry.get("datum"), str):
                            m_date = m_entry["datum"]
                            try:
                                _parse_calendar_date(m_date)
                            except ValueError:
                                out.append(
                                    f"{name}: spec.kosten.preise.modelle[{m_name!r}].datum ({m_date!r}) "
                                    "is not a valid calendar date"
                                )
                            if m_date in seen_m_dates:
                                out.append(
                                    f"{name}: spec.kosten.preise.modelle[{m_name!r}] duplicates effective date {m_date!r}"
                                )
                            seen_m_dates.add(m_date)
        invoices = kosten.get("providerRechnungen")
        if isinstance(invoices, list):
            seen_inv = set()
            for idx, inv in enumerate(invoices):
                if not isinstance(inv, dict):
                    continue
                if isinstance(inv.get("datum"), str):
                    try:
                        _parse_calendar_date(inv["datum"])
                    except ValueError:
                        out.append(
                            f"{name}: spec.kosten.providerRechnungen[{idx}].datum ({inv['datum']!r}) "
                            "is not a valid calendar date"
                        )
                inv_key = (inv.get("monat"), inv.get("provider"))
                if all(isinstance(v, str) for v in inv_key):
                    if inv_key in seen_inv:
                        out.append(
                            f"{name}: spec.kosten.providerRechnungen[{idx}] duplicates ({inv_key[0]}, {inv_key[1]})"
                        )
                    seen_inv.add(inv_key)
        k_api = kosten.get("api")
        if isinstance(k_api, dict) and k_api.get("enabled") is True:
            abbild = kosten.get("abbild")
            if isinstance(abbild, str) and abbild == "sha256:" + "0" * 64:
                out.append(f"{name}: spec.kosten.abbild must be a non-zero sha256 digest when spec.kosten.api.enabled is true")
            if not isinstance(spec.get("trustDomain"), str) or not spec.get("trustDomain"):
                out.append(f"{name}: spec.kosten.api.enabled: true requires spec.trustDomain")
            k_stream = k_api.get("stream")
            id_streams = dig(spec, "identity", "streams") or []
            if isinstance(k_stream, str):
                if k_stream == "unzugeordnet":
                    out.append(f"{name}: spec.kosten.api.stream must not be 'unzugeordnet'")
                elif not isinstance(id_streams, list) or k_stream not in id_streams:
                    out.append(f"{name}: spec.kosten.api.stream ({k_stream!r}) is not declared in spec.identity.streams")
            k_wb_ns = k_api.get("werkbankNamespace", "default")
            if isinstance(k_wb_ns, str) and k_wb_ns == "kube-system":
                out.append(f"{name}: spec.kosten.api.werkbankNamespace must not be 'kube-system'")
            k_rep = k_api.get("replicas", 1)
            if isinstance(k_rep, int) and not isinstance(k_rep, bool) and inst_typ == "prod" and k_rep < 2:
                out.append(f"{name}: spec.kosten.api.replicas ({k_rep}) must be >= 2 when spec.typ is 'prod'")
    return out


def manifest_findings(paths, schema, *, strict_dataclass_lattice=False):
    out, ports, owners, users, prefixes, trusts = [], {}, {}, [], {}, {}
    for path in paths:
        try:
            doc = parse_yaml(path.read_text(encoding="utf-8"))
        except (OSError, YamlError) as err:
            out.append(f"{path.name}: {err}")
            continue
        out += [f"{path.name}: {f}" for f in validate_schema(doc)]
        # One text form, so a line read by a pattern and a line read as YAML never differ (review k7).
        lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.startswith("  lebensdauer:")]
        if len(lines) != 1 or not re.fullmatch(r'  lebensdauer: ("?)(dauerhaft|[0-9]{4}-[0-9]{2}-[0-9]{2})\1', lines[0]):
            out.append(f'{path.name}: the line of lebensdauer is "  lebensdauer: <date or dauerhaft>", nothing after it')
        name, port = dig(doc, "metadata", "name"), dig(doc, "spec", "zugang", "tunnelPort")
        account_file = path.parent.parent / "konten" / f"{dig(doc, 'spec', 'account')}.yaml"
        konto = parse_yaml(account_file.read_text(encoding="utf-8")) if account_file.is_file() else None
        if konto is None:
            out.append(f"{path.name}: no account file infra/konten/{account_file.name} of spec.account")
        if dig(doc, "spec", "lebensdauer") != "dauerhaft" and dig(konto, "spec", "kontoweiteInstallation") == name:
            out.append(f"{path.name}: the kontoweiteInstallation of account {dig(doc, 'spec', 'account')} keeps lebensdauer dauerhaft; "
                       "throw-away is decided at birth (spec 11)")
        if name != path.stem:
            out.append(f"{path.name}: metadata.name {name!r} must equal the file name")
        out += manifest_findings_of(
            doc, path.name, konto, (path.parent.parent / "zentrale" / "eingabe" / path.name).is_file(),
            strict_dataclass_lattice=strict_dataclass_lattice,
        )
        connect = dig(doc, "spec", "workspaces", "connect")
        ctrl_ns = dig(doc, "spec", "workspaces", "controller", "namespace")
        es_file = path.parent.parent / "external-secrets" / "eingabe" / path.name
        if isinstance(connect, dict) and isinstance(ctrl_ns, str) and es_file.is_file():
            es_doc = parse_yaml(es_file.read_text(encoding="utf-8"))
            c_secret = connect.get("credentialsSecretName", "workspace-connect-oauth2")
            for section in ("namensraeume", "uebernahme", "erzeugen"):
                sec_entry = dig(es_doc, section, ctrl_ns)
                if isinstance(sec_entry, (list, dict)) and c_secret in sec_entry:
                    out.append(
                        f"{path.name}: external-secrets/eingabe/{path.name} {section}.{ctrl_ns} "
                        f"must not declare {c_secret!r} (owned solely by infra/zentrale/keycloak)"
                    )
        if isinstance(dig(doc, "spec", "core"), dict) and es_file.is_file():
            es_doc = parse_yaml(es_file.read_text(encoding="utf-8"))
            if not isinstance(dig(es_doc, "namensraeume"), dict) or "core" not in es_doc["namensraeume"]:
                out.append(
                    f"{path.name}: external-secrets/eingabe/{path.name} namensraeume must include 'core' "
                    "when spec.core is declared"
                )
            for section in ("namensraeume", "uebernahme", "erzeugen"):
                sec_entry = dig(es_doc, section, "core")
                sec_names = list(sec_entry.keys()) if isinstance(sec_entry, dict) else (list(sec_entry) if isinstance(sec_entry, list) else [])
                for sec_name in sec_names:
                    if isinstance(sec_name, str) and (sec_name == "kern-views-key" or SUBJECT_HMAC_OWNED_SECRET_RE.fullmatch(sec_name)):
                        out.append(
                            f"{path.name}: external-secrets/eingabe/{path.name} {section}.core "
                            f"must not declare {sec_name!r} (owned solely by infra/external-secrets)"
                        )
            model_secrets = sorted({
                s for m_key in ("hosted", "selfHosted", "systemOne")
                for s in [dig(doc, "spec", "core", "models", m_key, "auth", "secretName")]
                if isinstance(s, str) and s
            })
            if model_secrets:
                if not isinstance(dig(es_doc, "namensraeume"), dict) or "core-gateway" not in es_doc["namensraeume"]:
                    out.append(
                        f"{path.name}: external-secrets/eingabe/{path.name} namensraeume must include 'core-gateway' "
                        "when spec.core.models declares auth.secretName"
                    )
                for m_sec in model_secrets:
                    for section in ("namensraeume", "uebernahme", "erzeugen"):
                        sec_entry = dig(es_doc, section, "core-gateway")
                        if isinstance(sec_entry, (list, dict)) and m_sec in sec_entry:
                            out.append(
                                f"{path.name}: external-secrets/eingabe/{path.name} {section}.core-gateway "
                                f"must not declare {m_sec!r} (owned solely by infra/external-secrets)"
                            )
            rds_adapters = [
                a for a in (dig(doc, "spec", "core", "adapters") or [])
                if isinstance(a, dict) and a.get("kind") == "schema-pg-rds" and isinstance(a.get("name"), str)
            ]
            for rds_adapter in rds_adapters:
                adapter_ns = f"adapter-{rds_adapter['name']}"
                if not isinstance(dig(es_doc, "namensraeume"), dict) or adapter_ns not in es_doc["namensraeume"]:
                    out.append(
                        f"{path.name}: external-secrets/eingabe/{path.name} namensraeume must include {adapter_ns!r} "
                        "when spec.core.adapters declares kind: schema-pg-rds"
                    )
                ueb_entry = dig(es_doc, "uebernahme", adapter_ns)
                ueb_list = ueb_entry if isinstance(ueb_entry, list) else []
                for db_sec in ("enterprise-owner-db", "enterprise-api-db", "catalog-writer-db"):
                    if db_sec not in ueb_list:
                        out.append(
                            f"{path.name}: external-secrets/eingabe/{path.name} uebernahme.{adapter_ns} "
                            f"must include {db_sec!r} when spec.core.adapters declares kind: schema-pg-rds "
                            "(required for first-time PushSecret CreateSecret/TagResource)"
                        )
                    for section in ("namensraeume", "erzeugen"):
                        sec_entry = dig(es_doc, section, adapter_ns)
                        if isinstance(sec_entry, (list, dict)) and db_sec in sec_entry:
                            out.append(
                                f"{path.name}: external-secrets/eingabe/{path.name} {section}.{adapter_ns} "
                                f"must not declare {db_sec!r} (owned by PushSecret via uebernahme)"
                            )
                for section in ("namensraeume", "uebernahme", "erzeugen"):
                    sec_entry = dig(es_doc, section, adapter_ns)
                    for owned_sec in ("enterprise-seal-key", "enterprise-assertion-keys"):
                        if isinstance(sec_entry, (list, dict)) and owned_sec in sec_entry:
                            out.append(
                                f"{path.name}: external-secrets/eingabe/{path.name} {section}.{adapter_ns} "
                                f"must not declare {owned_sec!r} (owned solely by infra/external-secrets)"
                            )
                    core_entry = dig(es_doc, section, "core")
                    if isinstance(core_entry, (list, dict)) and "adapter-assertion-keys" in core_entry:
                        out.append(
                            f"{path.name}: external-secrets/eingabe/{path.name} {section}.core "
                            "must not declare 'adapter-assertion-keys' (owned solely by infra/external-secrets)"
                        )
            if isinstance(dig(doc, "spec", "core", "ruleStore"), dict):
                if not isinstance(dig(es_doc, "namensraeume"), dict) or "rule-store" not in es_doc["namensraeume"]:
                    out.append(
                        f"{path.name}: external-secrets/eingabe/{path.name} namensraeume must include 'rule-store' "
                        "when spec.core.ruleStore is declared"
                    )
                rs_ueb = dig(es_doc, "uebernahme", "rule-store")
                rs_ueb_list = rs_ueb if isinstance(rs_ueb, list) else []
                for db_sec in RULE_STORE_DB_SECRETS:
                    if db_sec not in rs_ueb_list:
                        out.append(
                            f"{path.name}: external-secrets/eingabe/{path.name} uebernahme.rule-store "
                            f"must include {db_sec!r} when spec.core.ruleStore is declared"
                        )
                    for section in ("namensraeume", "erzeugen"):
                        sec_entry = dig(es_doc, section, "rule-store")
                        if isinstance(sec_entry, (list, dict)) and db_sec in sec_entry:
                            out.append(
                                f"{path.name}: external-secrets/eingabe/{path.name} {section}.rule-store "
                                f"must not declare {db_sec!r} (owned by PushSecret via uebernahme)"
                            )
                for section in ("namensraeume", "uebernahme", "erzeugen"):
                    sec_entry = dig(es_doc, section, "rule-store")
                    for owned_sec in ("rule-store-seal-key", "rule-store-t6-seal-key"):
                        if isinstance(sec_entry, (list, dict)) and owned_sec in sec_entry:
                            out.append(
                                f"{path.name}: external-secrets/eingabe/{path.name} {section}.rule-store "
                                f"must not declare {owned_sec!r} (owned solely by infra/external-secrets)"
                            )
        if port is not None:
            if port in ports:
                out.append(f"{path.name}: tunnelPort {port} is also used by {ports[port]}")
            ports[port] = path.name
        # Account-wide names: one owner per registry, one prefix and one state without workspace per account.
        account, registry = dig(doc, "spec", "account"), dig(doc, "spec", "registry")
        if isinstance(registry, dict):
            where = f"{registry.get('account')}/{registry.get('region')}/{registry.get('pfad')}"
            if registry.get("art") == "eigen":
                if where in owners:
                    out.append(f"{path.name}: registry {where} is already owned by {owners[where]}; set art: vorhanden or another pfad")
                owners.setdefault(where, path.name)
            elif dig(konto, "spec", "kontoObjekte") != "vorhanden":
                # In an account of another owner the registry may be one that repository wrote.
                users.append((path.name, where))
        # Every installation has its own SPIRE root (docs/SPEC.md 4.5): no two share a trust domain.
        trust = dig(doc, "spec", "trustDomain")
        if trust is not None:
            if trust in trusts:
                out.append(f"{path.name}: spec.trustDomain {trust} is also used by {trusts[trust]}")
            trusts.setdefault(trust, path.name)
        praefix = dig(doc, "spec", "namen", "praefix")
        if praefix is not None:
            if (account, praefix) in prefixes:
                out.append(f"{path.name}: namen.praefix {praefix} is also used by {prefixes[account, praefix]} in account {account}")
            prefixes.setdefault((account, praefix), path.name)
    out += [f"{n}: registry {where} is vorhanden, but no Cell owns it (art: eigen)" for n, where in users if where not in owners]
    return out


def _find_value_or_key_refs(obj, target, path="$"):
    """Return JSONPath-like paths where any mapping key or scalar string value equals target."""
    hits = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(k, str) and k == target:
                hits.append(f"{path}.<key:{k}>")
            hits.extend(_find_value_or_key_refs(v, target, f"{path}.{k}"))
    elif isinstance(obj, list):
        for idx, v in enumerate(obj):
            hits.extend(_find_value_or_key_refs(v, target, f"{path}[{idx}]"))
    elif isinstance(obj, str) and obj == target:
        hits.append(path)
    return hits


def audit_data_class_migration(manifest_doc, declaration_dir=None, stream_docs=None, enterprise_docs=None):
    """Verify OD-NS-09 ordinal safety for retiring 'confidential' onto the canonical 5-class German enterprise lattice.

    When declaration_dir is provided, fails closed if the directory is empty/missing or lacks streams/, and scans EVERY
    **/*.yaml and **/*.yml file outside .git/ and top-level installation.yaml (covering streams/**, enterprise/**,
    kernel/enterprise.generated.yaml, adapters/**, and schedulers/**) for both mapping keys and scalar values equal to
    'confidential'.
    """
    ws_raw = dig(manifest_doc, "spec", "workspaces")
    if not isinstance(ws_raw, dict):
        return {
            "safe": False,
            "current_classes": [],
            "target_classes": [],
            "clearance": None,
            "clearance_index_before": None,
            "clearance_index_after": None,
            "ordinal_shifts": {},
            "scanned_files": [],
            "blocking_findings": ["manifest spec.workspaces must be a YAML mapping"],
        }
    raw_classes = ws_raw.get("dataClasses")
    if not isinstance(raw_classes, list) or not all(isinstance(c, str) for c in raw_classes):
        return {
            "safe": False,
            "current_classes": [],
            "target_classes": [],
            "clearance": ws_raw.get("hostedModelClearance"),
            "clearance_index_before": None,
            "clearance_index_after": None,
            "ordinal_shifts": {},
            "scanned_files": [],
            "blocking_findings": ["manifest spec.workspaces.dataClasses must be a list of strings"],
        }
    current = list(raw_classes)
    clearance = ws_raw.get("hostedModelClearance")
    blocking = []

    if "confidential" not in current:
        target = list(current)
    else:
        target = [c for c in current if c != "confidential"]
        german_present = [c for c in target if c in GERMAN_DATA_CLASSES]
        if not german_present:
            blocking.append("manifest uses standalone English dataClasses without German enterprise classes; no mixed-lattice migration applies")
        elif target != list(ENTERPRISE_DATA_CLASSES):
            blocking.append(f"post-removal dataClasses {target} does not match canonical enterprise lattice {list(ENTERPRISE_DATA_CLASSES)}")

    if clearance == "confidential":
        blocking.append("spec.workspaces.hostedModelClearance is 'confidential'; lower clearance before retiring 'confidential'")
    elif isinstance(clearance, str) and clearance not in target:
        blocking.append(f"spec.workspaces.hostedModelClearance {clearance!r} is absent from target dataClasses {target}")

    before_idx = current.index(clearance) if isinstance(clearance, str) and clearance in current else None
    after_idx = target.index(clearance) if isinstance(clearance, str) and clearance in target else None
    if before_idx is not None and after_idx is not None and before_idx != after_idx:
        blocking.append(
            f"W10 ordinal shift detected on hostedModelClearance {clearance!r}: index {before_idx} -> {after_idx} "
            "(confidential sits below or at hostedModelClearance)"
        )

    decls = ws_raw.get("declassifications")
    if isinstance(decls, list):
        for idx, dec in enumerate(decls):
            if isinstance(dec, dict) and dec.get("outputDataClass") == "confidential":
                blocking.append(f"spec.workspaces.declassifications[{idx}].outputDataClass still references 'confidential'")

    scanned_docs = {}
    for k, v in (stream_docs or {}).items():
        scanned_docs[k] = v
    for k, v in (enterprise_docs or {}).items():
        scanned_docs[k] = v
    if declaration_dir is not None:
        raw_dir = str(declaration_dir).strip()
        if not raw_dir:
            blocking.append("declaration_dir must be a non-empty path (unset $DECL_REPO is refused fail-closed)")
        else:
            decl_root = pathlib.Path(raw_dir)
            if not decl_root.is_dir():
                blocking.append(f"declaration_dir {raw_dir!r} does not exist or is not a directory")
            elif not (decl_root / "streams").is_dir():
                blocking.append(f"declaration_dir {raw_dir!r} lacks required streams/ directory")
            else:
                yaml_files = sorted(
                    p for p in decl_root.rglob("*")
                    if p.is_file()
                    and p.suffix.lower() in (".yaml", ".yml")
                    and ".git" not in p.relative_to(decl_root).parts
                    and p.relative_to(decl_root).as_posix() != "installation.yaml"
                )
                for p in yaml_files:
                    rel = p.relative_to(decl_root).as_posix()
                    try:
                        raw_text = p.read_text(encoding="utf-8")
                        if _pyyaml is not None:
                            docs = list(_pyyaml.safe_load_all(raw_text))
                        else:
                            chunks = [c for c in re.split(r"(?m)^---\s*$", raw_text) if c.strip()]
                            docs = [parse_yaml(c) for c in chunks]
                    except Exception as err:
                        if isinstance(err, (OSError, YamlError)) or (_pyyaml is not None and isinstance(err, _pyyaml.YAMLError)):
                            blocking.append(f"declaration file {rel} failed to parse: {err}")
                            continue
                        raise
                    scanned_docs[rel] = docs[0] if len(docs) == 1 else docs

    for doc_name, doc_obj in sorted(scanned_docs.items()):
        for hit in _find_value_or_key_refs(doc_obj, "confidential"):
            blocking.append(f"declaration {doc_name} ({hit}) still references 'confidential'")

    shifts = {c: (current.index(c), target.index(c)) for c in target if c in current}

    return {
        "safe": len(blocking) == 0,
        "current_classes": current,
        "target_classes": target,
        "clearance": clearance,
        "clearance_index_before": before_idx,
        "clearance_index_after": after_idx,
        "ordinal_shifts": shifts,
        "scanned_files": sorted(scanned_docs),
        "blocking_findings": blocking,
    }


def main(argv):
    if argv[:1] == ["--ausrollbar"]:
        if len(argv) != 2:
            print("usage: check.py --ausrollbar INSTALLATION", file=sys.stderr)
            return 2
        try:
            ausrollbar_von(HERE.parents[1], argv[1])
        except (OSError, YamlError, ValueError, KeyError, AttributeError) as error:
            print(f"not rollable: {error}", file=sys.stderr)
            return 1
        return 0
    if argv[:1] == ["--ende"]:
        if len(argv) not in (2, 3):
            print("usage: check.py --ende INSTALLATION [IDENTITY_JSON]", file=sys.stderr)
            return 2
        try:
            identitaet = json.loads(pathlib.Path(argv[2]).read_text(encoding="utf-8")) if len(argv) == 3 else None
            print(ende_von(HERE.parents[1], argv[1], identitaet))
        except (OSError, YamlError, ValueError, KeyError, AttributeError) as error:
            print(f"no teardown: {error}", file=sys.stderr)
            return 2
        return 0
    if argv[:1] == ["--audit-dataclass-migration"]:
        if len(argv) != 3:
            print("usage: check.py --audit-dataclass-migration MANIFEST.yaml DECLARATION_DIR", file=sys.stderr)
            return 2
        try:
            doc = parse_yaml(pathlib.Path(argv[1]).read_text(encoding="utf-8"))
            report = audit_data_class_migration(doc, declaration_dir=argv[2])
        except (OSError, YamlError, ValueError, AttributeError) as error:
            print(f"audit failed: {error}", file=sys.stderr)
            return 2
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0 if report["safe"] else 1
    strict_lattice = False
    args = list(argv)
    if "--strict-dataclass-lattice" in args:
        strict_lattice = True
        args = [a for a in args if a != "--strict-dataclass-lattice"]
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    paths = [pathlib.Path(a) for a in args] or sorted(HERE.glob("*.yaml"))
    findings = schema_findings(schema) + manifest_findings(paths, schema, strict_dataclass_lattice=strict_lattice)
    for line in findings:
        print(line, file=sys.stderr)
    print(f"installationen: {len(paths)} manifest(s), {len(findings)} finding(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
