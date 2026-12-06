#!/usr/bin/env python3
"""Vendored privacy policy validator and NFKC + UTS #39 confusable JSON scanner for ledger/.

Generated from and digest-pinned against ``ledger/privacy-policy.vendor.yaml`` (matching
``privacy-policy/v2``). Pure Python standard library (runs under ``python3 -S`` with zero
third-party dependencies).
"""

from __future__ import annotations

import hashlib
from pathlib import Path
import re
import unicodedata

VENDOR_POLICY_PATH = Path(__file__).resolve().parent / "privacy-policy.vendor.yaml"
VENDOR_POLICY_SCHEMA = "privacy-policy/v2"
VENDOR_POLICY_SHA256 = "ae5c86b9e587dd89184ac9f0ed9721d1b39c57461cf77365c7a76aad9c945e83"

K_MINIMUM = 5
REQUIRE_BETRIEBSVEREINBARUNG = True
TIER_A_AI_HUMAN_CADENCE = "monthly"

# UTS #39 confusable homoglyph map (Cyrillic, Greek, Latin-extended, Armenian/Cherokee, fullwidth/math)
# folded to lowercase ASCII before key/value checks. Any unmapped non-ASCII character left in a JSON key
# after NFKC + diacritic stripping + confusable folding fails closed.
_UTS39_CONFUSABLES: dict[str, str] = {
    # Cyrillic lowercase & uppercase
    "\u0430": "a", "\u0410": "a",
    "\u0432": "b", "\u0412": "b",
    "\u0441": "c", "\u0421": "c",
    "\u0435": "e", "\u0415": "e",
    "\u0451": "e", "\u0401": "e",
    "\u0454": "e", "\u0404": "e",
    "\u043d": "h", "\u041d": "h",
    "\u0456": "i", "\u0406": "i",
    "\u0457": "i", "\u0407": "i",
    "\u04cf": "l", "\u04c0": "l",
    "\u0458": "j", "\u0408": "j",
    "\u043a": "k", "\u041a": "k",
    "\u043c": "m", "\u041c": "m",
    "\u043e": "o", "\u041e": "o",
    "\u0440": "p", "\u0420": "p",
    "\u0455": "s", "\u0405": "s",
    "\u0442": "t", "\u0422": "t",
    "\u0443": "y", "\u0423": "y",
    "\u04af": "y", "\u04ae": "y",
    "\u0445": "x", "\u0425": "x",
    "\u0501": "d", "\u0500": "d",
    "\u051b": "q", "\u051a": "q",
    "\u051d": "w", "\u051c": "w",
    "\u0475": "v", "\u0474": "v",
    "\u04bb": "h", "\u04ba": "h",
    # Greek lowercase & uppercase
    "\u03b1": "a", "\u0391": "a",
    "\u03b2": "b", "\u0392": "b",
    "\u03b5": "e", "\u0395": "e",
    "\u03b6": "z", "\u0396": "z",
    "\u03b7": "n", "\u0397": "h",
    "\u03b9": "i", "\u0399": "i",
    "\u03ba": "k", "\u039a": "k",
    "\u03bc": "u", "\u039c": "m",
    "\u03bd": "v", "\u039d": "n",
    "\u03bf": "o", "\u039f": "o",
    "\u03c1": "p", "\u03a1": "p",
    "\u03c2": "c", "\u03f2": "c",
    "\u03c4": "t", "\u03a4": "t",
    "\u03c5": "u", "\u03a5": "y",
    "\u03c7": "x", "\u03a7": "x",
    "\u03f3": "j",
    # Latin / IPA lookalikes & German umlaut/eszett canonical folding
    "\u00df": "ss", "\u1e9e": "ss",
    "\u00e4": "ae", "\u00c4": "ae",
    "\u00f6": "oe", "\u00d6": "oe",
    "\u00fc": "ue", "\u00dc": "ue",
    "\u0131": "i",
    "\u0261": "g",
    "\u0269": "i",
    "\u0237": "j",
    "\u00f8": "o", "\u00d8": "o",
    "\u0142": "l", "\u0141": "l",
    # Armenian / Cherokee common homoglyphs
    "\u0570": "h",
    "\u0578": "n",
    "\u057d": "u",
    "\u0585": "o",
    "\u13a0": "d",
    "\u13a1": "r",
    "\u13a2": "t",
    "\u13b3": "w",
    "\u13bb": "h",
    "\u13c0": "g",
    "\u13c2": "h",
    "\u13cf": "b",
    "\u13da": "s",
    "\u13de": "l",
    "\u13df": "c",
    "\u13e2": "p",
    "\u13e6": "k",
}

EXPLICIT_SAFE_ACCOUNTING_KEYS: frozenset[str] = frozenset({
    "personalaufwand",
    "personalbewegung",
    "personalkosten_cent",
    "personentage",
})
_EXPLICIT_SAFE_COMPACT: frozenset[str] = frozenset(k.replace("_", "") for k in EXPLICIT_SAFE_ACCOUNTING_KEYS)

ALLOWED_OVERHEAD_PROCESS_FAMILIES: frozenset[str] = frozenset({
    "leistungsanfrage",
    "rechnung",
    "kostenrechnung",
    "kalkulation",
    "arbeitsmittel",
    "einsatz",
    "angebot",
})

FORBIDDEN_ART9_AND_HR_EVENT_TYPES: frozenset[str] = frozenset({
    "krankmeldung",
    "krankmeldung-verlaengert",
    "gesund-gemeldet",
    "eau-bereit",
    "personalantrag",
    "abwesenheit",
    "onboarding",
    "offboarding",
    "arbeitsvertrag",
    "personal",
})

FORBIDDEN_PERSON_EXACT_KEYS: frozenset[str] = frozenset({
    "person",
    "person_id",
    "personid",
    "personref",
    "mitarbeiter",
    "mitarbeiter_id",
    "employee",
    "employee_id",
    "benutzer",
    "user",
    "user_id",
    "username",
    "sub",
    "subject",
    "account",
    "account_id",
    "principal",
    "agent",
    "agent_id",
    "session",
    "session_id",
    "sandbox",
    "sandbox_id",
    "owner",
    "assignee",
    "reviewer",
    "approver",
    "requestedby",
    "approvedby",
    "createdby",
    "lastmodifiedby",
    "signer",
    "email",
    "vorname",
    "nachname",
})

# Additional ledger-specific person/contributor/account aliases kept in sync with api_server.py.
_EXTRA_FORBIDDEN_EXACT_COMPACT: frozenset[str] = frozenset({
    "personen",
    "personname",
    "perperson",
    "byperson",
    "personranking",
    "personscore",
    "personmetrics",
    "personaggregate",
    "subjectperson",
    "mitarbeitername",
    "benutzerid",
    "benutzername",
    "employeename",
    "users",
    "useremail",
    "mail",
    "emailaddress",
    "author",
    "committer",
    "contributor",
    "contributorid",
    "contributors",
    "bearbeiter",
    "firstname",
    "lastname",
    "fullname",
    "requester",
    "requesteraccount",
    "approveraccount",
    "signeraccount",
    "signers",
    "personalnummer",
    "sozialversicherung",
    "iban",
    "actor",
    "actorid",
    "ownerperson",
    "responsibleperson",
    "sandboxuid",
    "agentuid",
})

FORBIDDEN_SURVEILLANCE_KEYS: frozenset[str] = frozenset({
    "dwell_time",
    "dwell_ms",
    "verweildauer",
    "handle_time",
    "bearbeitungszeit",
    "reaktionszeit",
    "processing_speed",
    "speed",
    "velocity",
    "latency_per_person",
    "response_time_ms",
    "score",
    "performance_score",
    "reviewer_score",
    "leistungsbewertung",
    "ranking",
    "rangliste",
    "rating",
    "bewertung",
    "per_person_cost",
    "cost_per_employee",
    "kosten_pro_person",
    "kosten_je_mitarbeiter",
    "krankenstand",
    "fehlzeiten",
    "kirchensteuer",
    "schwerbehinderung",
})

FORBIDDEN_TIMING_KEYS: frozenset[str] = frozenset({
    "t_tx_ms",
    "t_admit_ms",
    "timestamp_ms",
    "epoch",
    "state_epoch",
    "intra_day_index",
    "tlog_leaf_index",
})

_ALL_FORBIDDEN_COMPACT: frozenset[str] = (
    frozenset(k.replace("_", "").replace("-", "") for k in FORBIDDEN_PERSON_EXACT_KEYS)
    | frozenset(k.replace("_", "").replace("-", "") for k in FORBIDDEN_SURVEILLANCE_KEYS)
    | frozenset(k.replace("_", "").replace("-", "") for k in FORBIDDEN_TIMING_KEYS)
    | frozenset(k.replace("_", "").replace("-", "") for k in FORBIDDEN_ART9_AND_HR_EVENT_TYPES)
    | _EXTRA_FORBIDDEN_EXACT_COMPACT
)

FORBIDDEN_SUBSTRINGS: tuple[str, ...] = (
    "person",
    "employee",
    "mitarbeiter",
    "email",
    "username",
    "benutzer",
    "vorname",
    "nachname",
    "contributor",
    "reviewer",
    "verweildauer",
    "dwell",
    "krankenstand",
    "kirchensteuer",
    "schwerbehinderung",
    "krankmeldung",
)

FORBIDDEN_VALUE_PREFIXES: tuple[str, ...] = (
    "person:",
    "user:",
    "mailto:",
    "acct:",
    "sub:",
)

_EVENT_TYPE_FIELD_NAMES: frozenset[str] = frozenset({
    "art",
    "eventtype",
    "prozessfamilie",
    "processfamily",
    "vorgang",
})

PERSON_ID_RE = re.compile(r"^p-[0-9]{4,}$", re.IGNORECASE)
EMAIL_VALUE_RE = re.compile(r"\b[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}\b", re.IGNORECASE)
SECRET_VALUE_RE = re.compile(
    r"eyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]*"
    r"|-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----"
    r"|\b(?:Bearer\s+\S+|Basic\s+[A-Za-z0-9+/=]{8,}\b|(?:AKIA|ASIA)[0-9A-Z]{16}\b"
    r"|(?:postgres(?:ql)?|mysql|mongodb|redis|amqps?|https?)://[^/\s:@]+:[^/\s@]+@"
    r"|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{16,}|glpat-[A-Za-z0-9_-]{16,}|sk-[A-Za-z0-9_-]{20,})",
    re.IGNORECASE,
)


def vendor_policy_sha256(policy_path: Path = VENDOR_POLICY_PATH) -> str:
    """Return the lowercase hex SHA-256 digest of ``privacy-policy.vendor.yaml``."""
    return hashlib.sha256(Path(policy_path).read_bytes()).hexdigest()


def verify_vendor_policy_digest(policy_path: Path = VENDOR_POLICY_PATH) -> str:
    """Fail closed if ``privacy-policy.vendor.yaml`` is missing or differs from the pinned SHA-256."""
    path = Path(policy_path)
    if not path.is_file():
        raise ValueError(f"vendored privacy policy missing at {path}")
    actual = vendor_policy_sha256(path)
    if actual != VENDOR_POLICY_SHA256:
        raise ValueError(
            f"vendored privacy policy digest mismatch: got {actual}, pinned {VENDOR_POLICY_SHA256}"
        )
    return actual


def _strip_yaml_comment(line: str) -> str:
    in_quote: str | None = None
    out: list[str] = []
    for ch in line:
        if in_quote:
            out.append(ch)
            if ch == in_quote:
                in_quote = None
        elif ch in ('"', "'"):
            in_quote = ch
            out.append(ch)
        elif ch == "#":
            break
        else:
            out.append(ch)
    return "".join(out).rstrip()


def _parse_yaml_scalar(raw: str) -> object:
    val = raw.strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
        return val[1:-1]
    if val == "true":
        return True
    if val == "false":
        return False
    if re.fullmatch(r"-?[0-9]+", val):
        return int(val)
    return val


def parse_vendor_policy(policy_path: Path = VENDOR_POLICY_PATH) -> dict[str, object]:
    """Parse ``privacy-policy.vendor.yaml`` using pure Python stdlib (zero third-party YAML deps)."""
    verify_vendor_policy_digest(policy_path)
    result: dict[str, object] = {}
    current_list_key: str | None = None
    for lineno, raw_line in enumerate(Path(policy_path).read_text(encoding="utf-8").splitlines(), 1):
        clean = _strip_yaml_comment(raw_line)
        if not clean.strip():
            continue
        indent = len(clean) - len(clean.lstrip(" "))
        stripped = clean.strip()
        if indent == 0:
            if ":" not in stripped:
                raise ValueError(f"privacy-policy.vendor.yaml line {lineno}: expected key: value")
            key, rest = stripped.split(":", 1)
            key = key.strip()
            rest = rest.strip()
            if rest == "":
                result[key] = []
                current_list_key = key
            else:
                result[key] = _parse_yaml_scalar(rest)
                current_list_key = None
        elif stripped.startswith("- "):
            if current_list_key is None or not isinstance(result.get(current_list_key), list):
                raise ValueError(f"privacy-policy.vendor.yaml line {lineno}: unexpected list item")
            item_raw = stripped[2:].strip()
            if item_raw.startswith("{") and item_raw.endswith("}"):
                obj: dict[str, object] = {}
                for part in item_raw[1:-1].split(","):
                    k, v = part.split(":", 1)
                    obj[k.strip()] = _parse_yaml_scalar(v)
                result[current_list_key].append(obj)  # type: ignore[union-attr]
            else:
                result[current_list_key].append(_parse_yaml_scalar(item_raw))  # type: ignore[union-attr]
        else:
            raise ValueError(f"privacy-policy.vendor.yaml line {lineno}: unsupported syntax {stripped!r}")
    return result


def fold_key_nfkc_uts39(raw_key: str) -> tuple[str, str]:
    """Fold ``raw_key`` via NFKC + UTS #39 confusables to ``(compact_ascii, snake_ascii)``.

    Fails closed (raises ``ValueError``) if any non-ASCII character remains after folding so
    novel homoglyphs cannot smuggle forbidden keys past the scanner.
    """
    nfkc = unicodedata.normalize("NFKC", raw_key)
    buf: list[str] = []
    for ch in nfkc:
        cat = unicodedata.category(ch)
        if cat in ("Cf", "Mn"):
            # Strip invisible zero-width format characters and combining marks.
            continue
        mapped = _UTS39_CONFUSABLES.get(ch)
        if mapped is not None:
            buf.append(mapped)
            continue
        if ch.isascii():
            buf.append(ch.lower())
            continue
        # Attempt NFD base-character decomposition for accented Latin letters (e.g., é -> e).
        decomposed = "".join(c for c in unicodedata.normalize("NFD", ch) if unicodedata.category(c) != "Mn")
        mapped_decomp = "".join(_UTS39_CONFUSABLES.get(c, c) for c in decomposed)
        if mapped_decomp and mapped_decomp.isascii():
            buf.append(mapped_decomp.lower())
            continue
        raise ValueError(f"unmapped non-ASCII character U+{ord(ch):04X} in key {raw_key!r}")

    folded = "".join(buf)
    compact = "".join(ch for ch in folded if ("a" <= ch <= "z") or ("0" <= ch <= "9"))
    snake = re.sub(r"[^a-z0-9]+", "_", folded).strip("_")
    return compact, snake


def is_forbidden_key(raw_key: str) -> tuple[bool, str]:
    """Return ``(True, reason)`` when ``raw_key`` violates ``privacy-policy/v2``, else ``(False, '')``."""
    try:
        compact, snake = fold_key_nfkc_uts39(raw_key)
    except ValueError as err:
        return True, f"non-ASCII/confusable key rejected fail-closed: {err}"

    if compact in _EXPLICIT_SAFE_COMPACT or snake in EXPLICIT_SAFE_ACCOUNTING_KEYS:
        return False, ""
    if compact in _ALL_FORBIDDEN_COMPACT:
        return True, f"forbidden privacy-policy/v2 key ({snake})"
    for sub in FORBIDDEN_SUBSTRINGS:
        if sub in compact:
            return True, f"forbidden privacy-policy/v2 substring {sub!r}"
    return False, ""


def _fold_value_for_scan(raw_value: str) -> str:
    nfkc = unicodedata.normalize("NFKC", raw_value)
    out: list[str] = []
    for ch in nfkc:
        if unicodedata.category(ch) in ("Cf", "Mn"):
            continue
        mapped = _UTS39_CONFUSABLES.get(ch)
        out.append(mapped if mapped is not None else ch)
    return "".join(out).strip()


def scan_json_privacy(
    value: object,
    path: str = "",
    *,
    error_cls: type[Exception] = ValueError,
    _parent_compact_key: str = "",
) -> None:
    """Recursively enforce ``privacy-policy/v2`` across a parsed JSON value."""
    if isinstance(value, dict):
        for k in sorted(value.keys()):
            if not isinstance(k, str):
                raise error_cls(f"Invariant 2 violation at {path}: non-string JSON key")
            forbidden, reason = is_forbidden_key(k)
            if forbidden:
                raise error_cls(f"Invariant 2 violation at {path}/{k}: {reason}")
            compact, _ = fold_key_nfkc_uts39(k)
            scan_json_privacy(value[k], f"{path}/{k}", error_cls=error_cls, _parent_compact_key=compact)
    elif isinstance(value, list):
        for idx, item in enumerate(value):
            scan_json_privacy(
                item,
                f"{path}[{idx}]",
                error_cls=error_cls,
                _parent_compact_key=_parent_compact_key,
            )
    elif isinstance(value, str):
        trimmed = value.strip()
        folded = _fold_value_for_scan(trimmed)
        lower = folded.lower()
        for pref in FORBIDDEN_VALUE_PREFIXES:
            if lower.startswith(pref):
                raise error_cls(f"Invariant 2 violation at {path}: forbidden personal value prefix")
        if _parent_compact_key in _EVENT_TYPE_FIELD_NAMES and lower in FORBIDDEN_ART9_AND_HR_EVENT_TYPES:
            raise error_cls(f"Invariant 2 violation at {path}: forbidden Art. 9 / HR event type")
        if (
            EMAIL_VALUE_RE.search(folded)
            or SECRET_VALUE_RE.search(trimmed)
            or PERSON_ID_RE.fullmatch(folded)
        ):
            raise error_cls(f"Invariant 2 violation at {path}: forbidden personal/secret value")
