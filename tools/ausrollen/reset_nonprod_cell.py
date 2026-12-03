#!/usr/bin/env python3
"""Domain-neutral, triple-gated Non-Prod (bau/exp) Full-Cell Generation & Reset CLI (Issue #175).

Strictly read-only / dry-run by default (`--dry-run`). Executing a reset requires explicit `--execute`,
`--confirm-installation <name>`, `--kube-context <context>`, `--phase {prepare,reconcile}`, and a strictly
step-by-one monotonic `--next-generation gen-NNNN` (`highest + 1`).

Fail-closed safety invariants (default installation tier = "prod"):
  1. Re-verifies the triple-gate against BOTH the local installation manifest YAML (including
     `infra/installationen/check.py` schema + manifest rules) AND live cluster attestation
     (`Application/argocd/host`, `Application/argocd/kernel`, and `core/*-input` `input.json`) before mutating
     anything:
       - Refuses `spec.typ == "prod"` (or missing/unknown tier).
       - Refuses `spec.datenklasse != "synthetisch"`.
       - Refuses `spec.lebensdauer == "dauerhaft"` unless explicit `spec.nonprod.allowCellReset: true` is attested
         in BOTH the local manifest and the live `Application/argocd/host` values.
       - Attests `metadata.name`, `spec.account`, `spec.region`, `spec.factory`, `spec.trustDomain`, and live
         `spec.betrieb != "schlaf"` (refusing sleeping installations and disposable rebuilds).
       - Refuses execution until `infra/host/chart/ci/kernel-contract/PIN.json` sets `kernelGeneration: true` AND
         the SHA-256-verified `values.schema.json` defines `properties.installation.properties.generation`.
  2. Enforces strictly monotonic step-by-one generation progression (`unset -> gen-0001 -> gen-0002 -> ... -> gen-9999`,
     excluding `gen-0000`) against both the manifest and the live cluster so re-initializing `kern` never collides
     with S3 WORM Object Lock objects or triggers D17 equivocation alerts.
  3. Zero enterprise domain names, zero table names, and zero RDS master credentials outside namespace `zentrale`:
       - `--phase prepare` drops `kern` (and `enterprise` when declared) with `DROP DATABASE ... WITH (FORCE)`
         strictly inside an ephemeral PSS-restricted namespace-`zentrale` Job, leaving `kern` unconnectable during
         the gap before `reconcile` so no old-generation pod can ever initialize an empty database.
       - `--phase reconcile` resumes ONLY `Application/argocd/host` first, waits until `Application/argocd/kernel`
         attests `next_generation` with zero running kernel node pods (avoiding PreSync `migrate` deadlock before
         `kern` exists), runs the ephemeral namespace-`zentrale` bootstrap Job (`bootstrap-kern.sql` +
         `bootstrap-enterprise.sql`), verifies post-bootstrap `core/*-input` (`input.json` or N56c chunked
         `manifest.json`) `origin` convergence to `<trustDomain>/<factory>/journal/<next_generation>`, and resumes
         `Application/argocd/installation` before verifying real Deployment readiness and
         `fabrik.example.org/cell-generation` + `sha256:` `migration-revision`-stamped Wave-1/Wave-2 Job completion.
  4. Never deletes Forgejo data, `keycloak`/`forgejo`/`rule_store` databases, OpenTofu-managed Keycloak objects
     (`probeUser`, service accounts, `/forgejo`, `/{factory}`, `/{factory}/{stream}`, and platform
     `admin`/`gitops`/`lead` groups), or unclassified human users.
"""

from __future__ import annotations

import argparse
import base64
import datetime
import hashlib
import importlib.util
import json
import os
import pathlib
import re
import signal
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable

import yaml

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
DEFAULT_PIN_PATH = REPO_ROOT / "infra" / "host" / "chart" / "ci" / "kernel-contract" / "PIN.json"
DEFAULT_ZENTRALE_VALUES = REPO_ROOT / "infra" / "zentrale" / "values.yaml"
DEFAULT_BOOTSTRAP_KERN_SQL = REPO_ROOT / "infra" / "datenbank" / "bootstrap-kern.sql"
DEFAULT_BOOTSTRAP_ENTERPRISE_SQL = REPO_ROOT / "infra" / "datenbank" / "bootstrap-enterprise.sql"
DEFAULT_RDS_CA_DIR = REPO_ROOT / "infra" / "datenbank" / "rds-ca"
DEFAULT_CHECK_PY = REPO_ROOT / "infra" / "installationen" / "check.py"

GENERATION_RE = re.compile(r"^gen-[0-9]{4}$")
ORIGIN_GENERATION_RE = re.compile(r"/journal/(gen-[0-9]{4})$")
INSTALLATION_NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,19}[a-z0-9]$")
FACTORY_RE = re.compile(r"^[a-z]([a-z0-9-]{0,28}[a-z0-9])?$")
REALM_RE = re.compile(r"^[a-z][a-z0-9-]{0,35}$")
DNS_LABEL_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
ACCOUNT_RE = re.compile(r"^[0-9]{12}$")
REGION_RE = re.compile(r"^[a-z]{2}(-[a-z]+)+-[0-9]+$")
CIDR_RE = re.compile(r"^[0-9]{1,3}(\.[0-9]{1,3}){3}/[0-9]{1,2}$")
KUBE_CONTEXT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@/-]{0,127}$")
RDS_HOST_RE = re.compile(r"^[a-z0-9-]+\.[a-z0-9]+\.([a-z]{2}(?:-[a-z]+)+-[0-9])\.rds\.amazonaws\.com$")
MASTER_SECRET_ARN_RE = re.compile(
    r"^arn:aws:secretsmanager:([a-z]{2}(?:-[a-z]+)+-[0-9]):([0-9]{12}):secret:rds!db-[0-9a-f-]+-[A-Za-z0-9]{6}$"
)
CERT_PEM_RE = re.compile(r"^(-----BEGIN CERTIFICATE-----\n[A-Za-z0-9+/=\n]+-----END CERTIFICATE-----\n?)+$")
POSTGRES_IMAGE_RE = re.compile(r"^[a-z0-9][a-z0-9._/-]*:[A-Za-z0-9._-]+@sha256:[0-9a-f]{64}$")

PLATFORM_LEAF_ROLES = frozenset({"admin", "gitops", "lead"})
PROTECTED_TOP_LEVEL_GROUPS = frozenset({"forgejo"})
RESERVED_USERNAMES = frozenset({"admin", "bootstrap", "bau-admin"})
# Default is attribute-only (fail-closed) so username prefixes alone never prune a human operator.
DEFAULT_SYNTHETIC_USER_PREFIXES: tuple[str, ...] = ()
TRUTHY_ATTRS = frozenset({"true", "1", "yes"})
ALLOWED_KEYCLOAK_HOSTS = frozenset({"keycloak.zentrale.svc.cluster.local"})
ALLOWED_KERNEL_API_HOSTS = frozenset({"nexus-kernel.core.svc.cluster.local", "nexus-kernel.core.svc"})
NONPROD_TYPS = frozenset({"bau", "exp"})

_CHECK_MODULE_CACHE: Any | None = None


class ResetGuardError(ValueError):
    """Fail-closed safety gate, triple-gate, monotonicity, pin-gate, or attestation refusal."""


class ResetExecutionError(RuntimeError):
    """Runtime execution failure during live non-prod cell reset."""


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse HTTP 30x redirects fail-closed so Authorization headers are never forwarded to another host."""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        raise ResetExecutionError(f"refused unexpected HTTP {code} redirect from {req.full_url!r}")


@dataclass(frozen=True)
class ManifestSummary:
    name: str
    typ: str
    datenklasse: str
    lebensdauer: str
    allow_cell_reset: bool
    factory: str
    trust_domain: str
    account: str
    region: str
    registry_base: str
    vpc_cidr: str
    realm: str
    group_scheme: str
    probe_user: str | None
    controller_namespace: str
    label_prefix: str
    kernel_ready: bool
    current_generation: str | None
    enterprise_adapter_name: str | None
    enterprise_schema_cm: str | None
    enterprise_catalog_cm: str | None
    enterprise_catalog_file: str | None
    enterprise_rds_ready: bool
    rds_instance_id: str
    active_schedulers: tuple[str, ...]
    declared_adapters: tuple[str, ...]
    declared_streams: tuple[str, ...] = ()


@dataclass(frozen=True)
class ClusterAttestation:
    host_name: str | None
    host_typ: str
    host_datenklasse: str | None
    host_lebensdauer: str | None
    host_allow_cell_reset: bool
    host_factory: str | None
    host_generation: str | None
    host_account: str | None
    host_region: str | None
    host_trust_domain: str | None
    host_betrieb: str | None
    host_sync_automated: bool | None
    kernel_app_present: bool
    kernel_app_typ: str
    kernel_app_factory: str | None
    kernel_app_trust_domain: str | None
    kernel_app_generation: str | None
    kernel_app_sync_automated: bool | None
    kernel_input_present: bool
    kernel_input_typ: str
    kernel_input_origin: str | None
    kernel_input_generation: str | None
    kernel_replicas: int | None = None


def parse_generation(value: Any, *, allow_none: bool = True, label: str = "generation") -> int:
    """Parse ^gen-[0-9]{4}$ (excluding gen-0000) into ordinal 1..9999, or 0 when None and allow_none=True."""
    if value is None or value == "":
        if allow_none:
            return 0
        raise ResetGuardError(f"{label}: generation is required and must match ^gen-[0-9]{{4}}$ (excluding gen-0000)")
    if not isinstance(value, str) or not GENERATION_RE.fullmatch(value) or value == "gen-0000":
        raise ResetGuardError(
            f"{label}: invalid generation {value!r} (must match ^gen-[0-9]{{4}}$ and must not be 'gen-0000')"
        )
    return int(value[4:])


def _parse_lebensdauer(value: Any) -> datetime.date | None:
    """Return None for 'dauerhaft', a real calendar date for YYYY-MM-DD, or raise ResetGuardError."""
    if value == "dauerhaft":
        return None
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ResetGuardError(f"spec.lebensdauer ({value!r}) must be 'dauerhaft' or calendar date YYYY-MM-DD")
    try:
        return datetime.date.fromisoformat(value)
    except ValueError:
        raise ResetGuardError(f"spec.lebensdauer ({value!r}) is not a valid calendar date") from None


def _load_repo_check_module() -> Any:
    """Import infra/installationen/check.py once so manifest checks reuse the repository's canonical validator."""
    global _CHECK_MODULE_CACHE
    if _CHECK_MODULE_CACHE is not None:
        return _CHECK_MODULE_CACHE
    if not DEFAULT_CHECK_PY.is_file():
        raise ResetGuardError(f"canonical validator not found: {DEFAULT_CHECK_PY}")
    spec = importlib.util.spec_from_file_location("_nexus_iac_installationen_check", DEFAULT_CHECK_PY)
    if spec is None or spec.loader is None:
        raise ResetGuardError(f"unable to load canonical validator from {DEFAULT_CHECK_PY}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    _CHECK_MODULE_CACHE = mod
    return mod


def check_kernel_generation_pin(pin_path: pathlib.Path = DEFAULT_PIN_PATH) -> tuple[bool, dict[str, Any]]:
    """Verify kernel-contract PIN.json + values.schema.json SHA-256 and flag/schema lockstep consistency."""
    if not pin_path.is_file():
        raise ResetGuardError(f"kernel-contract PIN file not found: {pin_path}")
    try:
        pin_doc = json.loads(pin_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ResetGuardError(f"cannot parse kernel-contract PIN.json ({pin_path}): {exc}") from exc
    if not isinstance(pin_doc, dict):
        raise ResetGuardError(f"kernel-contract PIN.json ({pin_path}) must be a JSON object")

    schema_path = pin_path.parent / "values.schema.json"
    expected_sha = (pin_doc.get("files") or {}).get("values.schema.json") if isinstance(pin_doc.get("files"), dict) else None
    if not schema_path.is_file():
        raise ResetGuardError(f"kernel-contract values.schema.json not found beside {pin_path}")
    try:
        raw_schema = schema_path.read_bytes()
    except OSError as exc:
        raise ResetGuardError(f"cannot read kernel-contract values.schema.json ({schema_path}): {exc}") from exc
    actual_sha = hashlib.sha256(raw_schema).hexdigest()
    if not isinstance(expected_sha, str) or actual_sha != expected_sha:
        raise ResetGuardError(
            f"kernel-contract values.schema.json sha256 ({actual_sha}) does not match PIN.json ({expected_sha!r})"
        )
    try:
        schema_doc = json.loads(raw_schema.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ResetGuardError(f"cannot parse kernel-contract values.schema.json ({schema_path}): {exc}") from exc
    if not isinstance(schema_doc, dict):
        raise ResetGuardError(f"kernel-contract values.schema.json ({schema_path}) must be a JSON object")

    raw_flag = pin_doc.get("kernelGeneration")
    if "kernelGeneration" in pin_doc and not isinstance(raw_flag, bool):
        raise ResetGuardError(
            f"kernel-contract PIN.json kernelGeneration must be a boolean when present (got {raw_flag!r})"
        )
    flag_on = raw_flag is True

    inst_props = ((schema_doc.get("properties") or {}).get("installation") or {}).get("properties")
    has_schema_key = isinstance(inst_props, dict) and "generation" in inst_props
    schema_is_obj = has_schema_key and isinstance(inst_props["generation"], dict)

    if flag_on != has_schema_key:
        raise ResetGuardError(
            "kernel-contract PIN.json kernelGeneration flag and values.schema.json properties.installation.generation "
            "disagree (both must be enabled together; refused fail-closed)"
        )
    if has_schema_key and not schema_is_obj:
        raise ResetGuardError(
            "kernel-contract values.schema.json properties.installation.generation must be a JSON Schema object"
        )

    enabled = flag_on and schema_is_obj
    return enabled, {
        "pinPath": str(pin_path),
        "commit": pin_doc.get("commit"),
        "kernelGeneration": enabled,
        "schemaDefinesGeneration": schema_is_obj,
    }


def _validate_manifest_with_check_py(
    doc: dict[str, Any],
    *,
    name: str,
    source: str,
    using_custom_pin: bool = False,
) -> None:
    """Delegate canonical Draft 2020-12 schema and manifest validation to infra/installationen/check.py."""
    check_mod = _load_repo_check_module()
    findings: list[str] = []
    try:
        for err in check_mod.validate_schema(doc):
            findings.append(f"{source}: {err}")
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        raise ResetGuardError(f"{source}: canonical schema validator (jv) failed: {exc}") from exc
    for finding in check_mod.manifest_findings_of(doc, name):
        # When an operator/test supplies an explicit --pin-file (verified separately by check_kernel_generation_pin),
        # ignore only the default-PIN-path refusal emitted by check.py's hardcoded KERNEL_PIN check.
        if using_custom_pin and "PIN.json sets kernelGeneration: true" in finding:
            continue
        findings.append(f"{source}: {finding}")
    if findings:
        raise ResetGuardError(
            "manifest failed canonical infra/installationen/check.py validation:\n  - " + "\n  - ".join(findings)
        )


def verify_manifest_triple_gate(
    doc: Any,
    *,
    source: str = "<manifest>",
    run_repo_check: bool = False,
    using_custom_pin: bool = False,
) -> ManifestSummary:
    """Enforce the fail-closed triple-gated Non-Prod Wall directly on a parsed installation manifest."""
    if not isinstance(doc, dict):
        raise ResetGuardError(f"{source}: installation manifest must be a YAML mapping")
    if doc.get("apiVersion") != "fabrik.example.org/v1alpha1" or doc.get("kind") != "Installation":
        raise ResetGuardError(
            f"{source}: expected apiVersion 'fabrik.example.org/v1alpha1' and kind 'Installation'"
        )
    metadata = doc.get("metadata")
    spec = doc.get("spec")
    if not isinstance(metadata, dict) or not isinstance(spec, dict):
        raise ResetGuardError(f"{source}: manifest requires mapping metadata and spec")
    name = metadata.get("name")
    if not isinstance(name, str) or not INSTALLATION_NAME_RE.fullmatch(name):
        raise ResetGuardError(f"{source}: invalid metadata.name {name!r}")

    if "wiederaufbauVon" in spec:
        raise ResetGuardError(
            f"{source}: disposable rebuild (spec.wiederaufbauVon) is refused; destroy via rebuild path instead"
        )
    if spec.get("betrieb") == "schlaf":
        raise ResetGuardError(
            f"{source}: installation {name!r} sleeps (spec.betrieb: schlaf); wake it before running a cell reset"
        )

    # Gate 1 (default = "prod", fail-closed).
    inst_typ = spec.get("typ", "prod")
    if inst_typ == "prod":
        raise ResetGuardError(
            f"{source}: refused fail-closed — spec.typ is 'prod' (non-prod full-cell reset is strictly forbidden on prod)"
        )
    if not isinstance(inst_typ, str) or inst_typ not in NONPROD_TYPS:
        raise ResetGuardError(
            f"{source}: refused fail-closed — spec.typ {inst_typ!r} is not in ('bau', 'exp')"
        )

    # Gate 2: synthetic data only.
    datenklasse = spec.get("datenklasse")
    if datenklasse != "synthetisch":
        raise ResetGuardError(
            f"{source}: refused fail-closed — spec.datenklasse must be 'synthetisch' (got {datenklasse!r})"
        )

    # Gate 3: non-permanent lebensdauer OR explicit spec.nonprod.allowCellReset: true.
    lebensdauer = spec.get("lebensdauer")
    end_date = _parse_lebensdauer(lebensdauer)
    allow_cell_reset = False
    if "nonprod" in spec:
        nonprod = spec.get("nonprod")
        if not isinstance(nonprod, dict):
            raise ResetGuardError(f"{source}: spec.nonprod must be a mapping")
        extra_keys = sorted(k for k in nonprod if k != "allowCellReset")
        if extra_keys:
            raise ResetGuardError(f"{source}: spec.nonprod contains unsupported keys {extra_keys}")
        if "allowCellReset" in nonprod:
            if not isinstance(nonprod["allowCellReset"], bool):
                raise ResetGuardError(f"{source}: spec.nonprod.allowCellReset must be a boolean")
            allow_cell_reset = nonprod["allowCellReset"]
    if end_date is None and not allow_cell_reset:
        raise ResetGuardError(
            f"{source}: refused fail-closed — spec.lebensdauer is 'dauerhaft' without explicit spec.nonprod.allowCellReset: true"
        )

    if run_repo_check:
        _validate_manifest_with_check_py(doc, name=name, source=source, using_custom_pin=using_custom_pin)

    # Core and platform coordinates.
    core = spec.get("core")
    if not isinstance(core, dict):
        raise ResetGuardError(f"{source}: spec.core is required for non-prod full-cell reset")
    current_gen = core.get("generation")
    if current_gen is not None:
        parse_generation(current_gen, allow_none=False, label=f"{source}: spec.core.generation")

    factory = spec.get("factory")
    if not isinstance(factory, str) or not FACTORY_RE.fullmatch(factory):
        raise ResetGuardError(f"{source}: invalid or missing spec.factory {factory!r}")
    trust_domain = spec.get("trustDomain")
    if not isinstance(trust_domain, str) or not trust_domain:
        raise ResetGuardError(f"{source}: missing spec.trustDomain")
    account = spec.get("account")
    if not isinstance(account, str) or not ACCOUNT_RE.fullmatch(account):
        raise ResetGuardError(f"{source}: invalid spec.account {account!r}")
    region = spec.get("region")
    if not isinstance(region, str) or not REGION_RE.fullmatch(region):
        raise ResetGuardError(f"{source}: invalid spec.region {region!r}")
    vpc_cidr = (spec.get("netz") or {}).get("cidr") if isinstance(spec.get("netz"), dict) else None
    if not isinstance(vpc_cidr, str) or not CIDR_RE.fullmatch(vpc_cidr):
        raise ResetGuardError(f"{source}: invalid spec.netz.cidr {vpc_cidr!r}")

    # spec.registry is optional (matches infra/cell-addons/main.tf:88).
    registry = spec.get("registry")
    if registry is None:
        pfad = ""
    elif isinstance(registry, dict):
        raw_pfad = registry.get("pfad", "")
        if not isinstance(raw_pfad, str):
            raise ResetGuardError(f"{source}: invalid spec.registry.pfad")
        if raw_pfad and not re.fullmatch(r"[a-z0-9][a-z0-9._/-]*", raw_pfad):
            raise ResetGuardError(f"{source}: invalid spec.registry.pfad {raw_pfad!r}")
        pfad = raw_pfad.strip("/")
    else:
        raise ResetGuardError(f"{source}: spec.registry must be a mapping when present")
    registry_base = f"{account}.dkr.ecr.{region}.amazonaws.com/{pfad}".rstrip("/")

    identity = spec.get("identity")
    if not isinstance(identity, dict):
        raise ResetGuardError(f"{source}: missing spec.identity")
    realm = identity.get("realm")
    if not isinstance(realm, str) or not REALM_RE.fullmatch(realm):
        raise ResetGuardError(f"{source}: invalid spec.identity.realm {realm!r}")
    group_scheme = identity.get("groupScheme")
    if group_scheme != "/{factory}/{stream}/{role}":
        raise ResetGuardError(
            f"{source}: spec.identity.groupScheme must be '/{{factory}}/{{stream}}/{{role}}' (got {group_scheme!r})"
        )
    probe_raw = identity.get("probeUser")
    probe_user: str | None = None
    if probe_raw is not None:
        if isinstance(probe_raw, dict) and isinstance(probe_raw.get("name"), str) and probe_raw["name"]:
            probe_user = probe_raw["name"]
        else:
            raise ResetGuardError(
                f"{source}: invalid spec.identity.probeUser (expected mapping with non-empty string 'name')"
            )
    streams_raw = identity.get("streams") or []
    if not isinstance(streams_raw, list):
        raise ResetGuardError(f"{source}: spec.identity.streams must be a list")
    declared_streams: list[str] = []
    for idx, stream_name in enumerate(streams_raw):
        if not isinstance(stream_name, str) or not DNS_LABEL_RE.fullmatch(stream_name):
            raise ResetGuardError(f"{source}: spec.identity.streams[{idx}] invalid stream name {stream_name!r}")
        declared_streams.append(stream_name)

    ws = spec.get("workspaces")
    if not isinstance(ws, dict):
        raise ResetGuardError(f"{source}: missing spec.workspaces")
    label_prefix = ws.get("labelPrefix")
    if not isinstance(label_prefix, str) or not label_prefix:
        raise ResetGuardError(f"{source}: missing spec.workspaces.labelPrefix")
    ctrl = ws.get("controller")
    ctrl_ns = ctrl.get("namespace") if isinstance(ctrl, dict) else None
    if not isinstance(ctrl_ns, str) or not DNS_LABEL_RE.fullmatch(ctrl_ns):
        raise ResetGuardError(f"{source}: invalid spec.workspaces.controller.namespace {ctrl_ns!r}")

    adapters_raw = core.get("adapters") or []
    if not isinstance(adapters_raw, list):
        raise ResetGuardError(f"{source}: spec.core.adapters must be a list")
    declared_adapters: list[str] = []
    seen_adapters: set[str] = set()
    rds_adapters: list[dict[str, Any]] = []
    for idx, entry in enumerate(adapters_raw):
        if not isinstance(entry, dict):
            raise ResetGuardError(f"{source}: spec.core.adapters[{idx}] must be a mapping")
        aname = entry.get("name")
        if not isinstance(aname, str) or not DNS_LABEL_RE.fullmatch(aname):
            raise ResetGuardError(f"{source}: spec.core.adapters[{idx}].name invalid DNS label {aname!r}")
        if aname in seen_adapters:
            raise ResetGuardError(f"{source}: duplicate adapter name {aname!r}")
        seen_adapters.add(aname)
        declared_adapters.append(aname)
        if entry.get("kind") == "schema-pg-rds":
            rds_adapters.append(entry)
    if len(rds_adapters) > 1:
        raise ResetGuardError(f"{source}: at most one kind: schema-pg-rds adapter may be declared")
    ent_name = ent_schema_cm = ent_catalog_cm = ent_catalog_file = None
    ent_ready = False
    if rds_adapters:
        ent = rds_adapters[0]
        ent_name = ent["name"]
        rds_cfg = ent.get("rds") if isinstance(ent.get("rds"), dict) else {}
        ent_schema_cm = rds_cfg.get("schemaConfigMap") if isinstance(rds_cfg.get("schemaConfigMap"), str) else None
        ent_catalog_cm = rds_cfg.get("catalogConfigMap") if isinstance(rds_cfg.get("catalogConfigMap"), str) else None
        ent_catalog_file = rds_cfg.get("catalogFile") if isinstance(rds_cfg.get("catalogFile"), str) else None
        ent_ready = rds_cfg.get("ready") is True

    schedulers_raw = core.get("schedulers") or []
    if not isinstance(schedulers_raw, list):
        raise ResetGuardError(f"{source}: spec.core.schedulers must be a list")
    active_schedulers_list: list[str] = []
    seen_schedulers: set[str] = set()
    for idx, entry in enumerate(schedulers_raw):
        if not isinstance(entry, dict):
            raise ResetGuardError(f"{source}: spec.core.schedulers[{idx}] must be a mapping")
        sname = entry.get("name")
        if not isinstance(sname, str) or not DNS_LABEL_RE.fullmatch(sname):
            raise ResetGuardError(f"{source}: spec.core.schedulers[{idx}].name invalid DNS label {sname!r}")
        if sname in seen_schedulers:
            raise ResetGuardError(f"{source}: duplicate scheduler name {sname!r}")
        seen_schedulers.add(sname)
        lifecycle = entry.get("lifecycle", "active")
        if lifecycle not in ("active", "disabled"):
            raise ResetGuardError(f"{source}: spec.core.schedulers[{idx}].lifecycle invalid {lifecycle!r}")
        if lifecycle != "disabled":
            active_schedulers_list.append(sname)

    db_cfg = spec.get("datenbank") if isinstance(spec.get("datenbank"), dict) else {}
    endpunkt = db_cfg.get("endpunkt")
    rds_instance_id = endpunkt if isinstance(endpunkt, str) and endpunkt else f"{name}-zentrale"

    return ManifestSummary(
        name=name,
        typ=inst_typ,
        datenklasse=datenklasse,
        lebensdauer=lebensdauer,
        allow_cell_reset=allow_cell_reset,
        factory=factory,
        trust_domain=trust_domain,
        account=account,
        region=region,
        registry_base=registry_base,
        vpc_cidr=vpc_cidr,
        realm=realm,
        group_scheme=group_scheme,
        probe_user=probe_user,
        controller_namespace=ctrl_ns,
        label_prefix=label_prefix,
        kernel_ready=core.get("kernelReady") is True,
        current_generation=current_gen,
        enterprise_adapter_name=ent_name,
        enterprise_schema_cm=ent_schema_cm,
        enterprise_catalog_cm=ent_catalog_cm,
        enterprise_catalog_file=ent_catalog_file,
        enterprise_rds_ready=ent_ready,
        rds_instance_id=rds_instance_id,
        active_schedulers=tuple(sorted(active_schedulers_list)),
        declared_adapters=tuple(sorted(declared_adapters)),
        declared_streams=tuple(sorted(declared_streams)),
    )


def load_manifest_file(
    manifest_path: pathlib.Path,
    *,
    run_repo_check: bool = True,
    using_custom_pin: bool = False,
) -> ManifestSummary:
    """Read and triple-gate-validate an installation YAML manifest from disk (delegating to check.py)."""
    if manifest_path.is_symlink():
        raise ResetGuardError(f"{manifest_path}: symbolic link manifest is refused")
    if not manifest_path.is_file():
        raise ResetGuardError(f"{manifest_path}: manifest file not found")
    try:
        raw = manifest_path.read_text(encoding="utf-8")
        doc = yaml.safe_load(raw)
    except (OSError, yaml.YAMLError) as exc:
        raise ResetGuardError(f"{manifest_path}: failed to read/parse YAML: {exc}") from exc
    return verify_manifest_triple_gate(
        doc,
        source=str(manifest_path),
        run_repo_check=run_repo_check,
        using_custom_pin=using_custom_pin,
    )


def _extract_app_sync_automated(app_obj: dict[str, Any] | None) -> bool | None:
    if not isinstance(app_obj, dict):
        return None
    spec = app_obj.get("spec")
    if not isinstance(spec, dict):
        return None
    sync_policy = spec.get("syncPolicy")
    if not isinstance(sync_policy, dict):
        return False
    return isinstance(sync_policy.get("automated"), dict)


def _extract_kernel_app_generation(kernel_app: dict[str, Any] | None) -> str | None:
    if not isinstance(kernel_app, dict):
        return None
    sources = (kernel_app.get("spec") or {}).get("sources") if isinstance(kernel_app.get("spec"), dict) else None
    if not isinstance(sources, list):
        return None
    for src in sources:
        if isinstance(src, dict) and isinstance(src.get("helm"), dict) and isinstance(src["helm"].get("valuesObject"), dict):
            inst_obj = src["helm"]["valuesObject"].get("installation")
            if isinstance(inst_obj, dict):
                raw = inst_obj.get("generation")
                return raw if isinstance(raw, str) and raw else None
    return None


def _reassemble_kernel_input_doc(
    kernel_input_cm: dict[str, Any],
    part_cms_by_name: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Decode single-ConfigMap input.json OR N56c chunked manifest.json + <name>-0..N-1 binaryData parts with SHA-256 verification."""
    data = kernel_input_cm.get("data")
    if not isinstance(data, dict):
        raise ResetGuardError("live kernel input ConfigMap lacks mapping data")
    if isinstance(data.get("input.json"), str):
        try:
            doc = json.loads(data["input.json"])
        except json.JSONDecodeError as exc:
            raise ResetGuardError(f"live kernel input ConfigMap contains invalid input.json: {exc}") from exc
        if not isinstance(doc, dict):
            raise ResetGuardError("live kernel input.json must be a JSON object")
        return doc
    if isinstance(data.get("manifest.json"), str):
        try:
            manifest_obj = json.loads(data["manifest.json"])
            if isinstance(manifest_obj, str):
                manifest_obj = json.loads(manifest_obj)
        except json.JSONDecodeError as exc:
            raise ResetGuardError(f"live kernel input ConfigMap contains invalid manifest.json: {exc}") from exc
        if not isinstance(manifest_obj, dict):
            raise ResetGuardError("live kernel manifest.json must be a JSON object")
        digest = manifest_obj.get("digest")
        parts = manifest_obj.get("parts")
        if not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            raise ResetGuardError(f"live kernel manifest.json has invalid digest {digest!r}")
        if not isinstance(parts, int) or isinstance(parts, bool) or parts < 1 or parts > 1024:
            raise ResetGuardError(f"live kernel manifest.json has invalid parts count {parts!r}")
        base_name = ((kernel_input_cm.get("metadata") or {}).get("name")) or ""
        if not isinstance(base_name, str) or not base_name:
            raise ResetGuardError("chunked kernel input ConfigMap lacks metadata.name")
        parts_map = part_cms_by_name or {}
        chunks: list[bytes] = []
        for idx in range(parts):
            part_cm_name = f"{base_name}-{idx}"
            part_cm = parts_map.get(part_cm_name)
            if not isinstance(part_cm, dict):
                raise ResetGuardError(f"chunked kernel input ConfigMap missing part {part_cm_name!r}")
            part_key = f"part-{idx:04d}"
            bdata = part_cm.get("binaryData") if isinstance(part_cm.get("binaryData"), dict) else {}
            tdata = part_cm.get("data") if isinstance(part_cm.get("data"), dict) else {}
            if isinstance(bdata.get(part_key), str):
                try:
                    chunks.append(base64.b64decode(bdata[part_key]))
                except ValueError as exc:
                    raise ResetGuardError(f"chunked kernel input part {part_cm_name}/{part_key} invalid base64: {exc}") from exc
            elif isinstance(tdata.get(part_key), str):
                chunks.append(tdata[part_key].encode("utf-8"))
            else:
                raise ResetGuardError(f"chunked kernel input part {part_cm_name} lacks key {part_key!r}")
        raw_bytes = b"".join(chunks)
        actual_digest = f"sha256:{hashlib.sha256(raw_bytes).hexdigest()}"
        if actual_digest != digest:
            raise ResetGuardError(
                f"chunked kernel input SHA-256 mismatch: reassembled {actual_digest} != manifest {digest}"
            )
        try:
            doc = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ResetGuardError(f"reassembled chunked kernel input JSON is invalid: {exc}") from exc
        if not isinstance(doc, dict):
            raise ResetGuardError("reassembled chunked kernel input must be a JSON object")
        return doc
    raise ResetGuardError("live kernel input ConfigMap lacks both data['input.json'] and data['manifest.json']")


def _parse_generation_from_origin(origin: str | None) -> str | None:
    """Extract optional trailing generation from nexus_v2 input.json origin (`<td_or_host>/<factory>/journal[/<gen-NNNN>]`).

    Anchored strictly after `/journal/` so a factory named `gen-NNNN` (`<td_or_host>/gen-0001/journal`) never false-matches.
    """
    if not isinstance(origin, str) or not origin:
        return None
    m = ORIGIN_GENERATION_RE.search(origin)
    if not m:
        return None
    gen = m.group(1)
    parse_generation(gen, allow_none=False, label="kernel input.json origin generation")
    return gen


def _extract_kernel_input_generation(
    kernel_input_cm: dict[str, Any] | None,
    part_cms_by_name: dict[str, dict[str, Any]] | None = None,
) -> str | None:
    if not isinstance(kernel_input_cm, dict):
        return None
    try:
        doc = _reassemble_kernel_input_doc(kernel_input_cm, part_cms_by_name)
        origin = doc.get("origin")
        return _parse_generation_from_origin(origin if isinstance(origin, str) else None)
    except ResetGuardError:
        return None


def parse_cluster_attestation_objects(
    host_app: dict[str, Any] | None,
    kernel_app: dict[str, Any] | None,
    kernel_input_cm: dict[str, Any] | None,
    *,
    kernel_replicas: int | None = None,
    kernel_input_parts: dict[str, dict[str, Any]] | None = None,
) -> ClusterAttestation:
    """Extract attested non-prod fields from raw Kubernetes objects; every missing typ defaults to 'prod' fail-closed."""
    if not isinstance(host_app, dict):
        raise ResetGuardError("live cluster attestation failed: Application/argocd/host is missing or unreadable")
    helm_values_raw = (
        (host_app.get("spec") or {}).get("source", {}).get("helm", {}).get("values")
        if isinstance(host_app.get("spec"), dict)
        else None
    )
    if isinstance(helm_values_raw, str):
        try:
            host_vals = yaml.safe_load(helm_values_raw)
        except yaml.YAMLError as exc:
            raise ResetGuardError(f"live Application/argocd/host values YAML is invalid: {exc}") from exc
    elif isinstance(helm_values_raw, dict):
        host_vals = helm_values_raw
    else:
        raise ResetGuardError("live Application/argocd/host lacks spec.source.helm.values")
    if not isinstance(host_vals, dict):
        raise ResetGuardError("live Application/argocd/host spec.source.helm.values must be a mapping")

    host_meta = host_vals.get("metadata") if isinstance(host_vals.get("metadata"), dict) else {}
    host_spec = host_vals.get("spec") if isinstance(host_vals.get("spec"), dict) else {}
    host_nonprod = host_spec.get("nonprod") if isinstance(host_spec.get("nonprod"), dict) else {}
    host_core = host_spec.get("core") if isinstance(host_spec.get("core"), dict) else {}

    host_typ_raw = host_spec.get("typ")
    host_typ = host_typ_raw if isinstance(host_typ_raw, str) and host_typ_raw else "prod"

    # Extract Application/argocd/kernel Layer-2 valuesObject (fail-closed typ="prod" when omitted).
    k_present = isinstance(kernel_app, dict)
    k_typ = "prod"
    k_factory = None
    k_td = None
    k_gen = None
    if k_present:
        sources = (kernel_app.get("spec") or {}).get("sources") if isinstance(kernel_app.get("spec"), dict) else None
        values_obj = None
        if isinstance(sources, list):
            for src in sources:
                if isinstance(src, dict) and isinstance(src.get("helm"), dict) and isinstance(src["helm"].get("valuesObject"), dict):
                    values_obj = src["helm"]["valuesObject"]
                    break
        inst_obj = values_obj.get("installation") if isinstance(values_obj, dict) and isinstance(values_obj.get("installation"), dict) else {}
        k_typ_raw = inst_obj.get("typ")
        k_typ = k_typ_raw if isinstance(k_typ_raw, str) and k_typ_raw else "prod"
        k_factory = inst_obj.get("factory") if isinstance(inst_obj.get("factory"), str) else None
        k_td = inst_obj.get("trustDomain") if isinstance(inst_obj.get("trustDomain"), str) else None
        k_gen_raw = inst_obj.get("generation")
        k_gen = k_gen_raw if isinstance(k_gen_raw, str) and k_gen_raw else None

    # Extract core/*-input ConfigMap (input.json or N56c chunked manifest.json; fail-closed installation_typ="prod").
    in_present = isinstance(kernel_input_cm, dict)
    in_typ = "prod"
    in_origin = None
    in_gen = None
    if in_present:
        in_doc = _reassemble_kernel_input_doc(kernel_input_cm, kernel_input_parts)
        in_typ_raw = in_doc.get("installation_typ")
        in_typ = in_typ_raw if isinstance(in_typ_raw, str) and in_typ_raw else "prod"
        in_origin = in_doc.get("origin") if isinstance(in_doc.get("origin"), str) else None
        in_gen = _parse_generation_from_origin(in_origin)

    host_gen_raw = host_core.get("generation")
    host_gen = host_gen_raw if isinstance(host_gen_raw, str) and host_gen_raw else None

    return ClusterAttestation(
        host_name=host_meta.get("name") if isinstance(host_meta.get("name"), str) else None,
        host_typ=host_typ,
        host_datenklasse=host_spec.get("datenklasse") if isinstance(host_spec.get("datenklasse"), str) else None,
        host_lebensdauer=host_spec.get("lebensdauer") if isinstance(host_spec.get("lebensdauer"), str) else None,
        host_allow_cell_reset=host_nonprod.get("allowCellReset") is True,
        host_factory=host_spec.get("factory") if isinstance(host_spec.get("factory"), str) else None,
        host_generation=host_gen,
        host_account=host_spec.get("account") if isinstance(host_spec.get("account"), str) else None,
        host_region=host_spec.get("region") if isinstance(host_spec.get("region"), str) else None,
        host_trust_domain=host_spec.get("trustDomain") if isinstance(host_spec.get("trustDomain"), str) else None,
        host_betrieb=host_spec.get("betrieb") if isinstance(host_spec.get("betrieb"), str) else None,
        host_sync_automated=_extract_app_sync_automated(host_app),
        kernel_app_present=k_present,
        kernel_app_typ=k_typ,
        kernel_app_factory=k_factory,
        kernel_app_trust_domain=k_td,
        kernel_app_generation=k_gen,
        kernel_app_sync_automated=_extract_app_sync_automated(kernel_app),
        kernel_input_present=in_present,
        kernel_input_typ=in_typ,
        kernel_input_origin=in_origin,
        kernel_input_generation=in_gen,
        kernel_replicas=kernel_replicas,
    )


def verify_cluster_attestation(
    manifest: ManifestSummary,
    att: ClusterAttestation,
    *,
    next_generation: str,
    phase: str,
) -> dict[str, Any]:
    """Re-verify triple-gate, full cluster identity, and step-by-one monotonic generation fail-closed."""
    if att.host_name != manifest.name:
        raise ResetGuardError(
            f"live cluster attestation mismatch: Application/argocd/host names installation {att.host_name!r}, "
            f"expected {manifest.name!r}"
        )
    if att.host_account != manifest.account:
        raise ResetGuardError(
            f"live cluster attestation mismatch: Application/argocd/host account {att.host_account!r} "
            f"differs from manifest account {manifest.account!r}"
        )
    if att.host_region != manifest.region:
        raise ResetGuardError(
            f"live cluster attestation mismatch: Application/argocd/host region {att.host_region!r} "
            f"differs from manifest region {manifest.region!r}"
        )
    if att.host_trust_domain != manifest.trust_domain:
        raise ResetGuardError(
            f"live cluster attestation mismatch: Application/argocd/host trustDomain {att.host_trust_domain!r} "
            f"differs from manifest trustDomain {manifest.trust_domain!r}"
        )
    if att.host_betrieb == "schlaf":
        raise ResetGuardError(
            "live cluster attestation refused fail-closed: live Application/argocd/host reports spec.betrieb='schlaf' "
            "(wake the installation before running a cell reset)"
        )
    if att.host_typ == "prod" or att.host_typ not in NONPROD_TYPS:
        raise ResetGuardError(
            f"live cluster attestation refused fail-closed: Application/argocd/host attests spec.typ={att.host_typ!r}"
        )
    if att.host_typ != manifest.typ:
        raise ResetGuardError(
            f"live cluster attestation mismatch: live spec.typ={att.host_typ!r} differs from manifest spec.typ={manifest.typ!r}"
        )
    if att.host_datenklasse != "synthetisch":
        raise ResetGuardError(
            f"live cluster attestation refused fail-closed: Application/argocd/host attests datenklasse={att.host_datenklasse!r} (expected 'synthetisch')"
        )
    if att.host_factory != manifest.factory:
        raise ResetGuardError(
            f"live cluster attestation mismatch: live factory={att.host_factory!r} differs from manifest factory={manifest.factory!r}"
        )
    live_end_date = _parse_lebensdauer(att.host_lebensdauer)
    if live_end_date is None and not att.host_allow_cell_reset:
        raise ResetGuardError(
            "live cluster attestation refused fail-closed: live Application/argocd/host has lebensdauer='dauerhaft' "
            "without live spec.nonprod.allowCellReset: true (apply infra/cell-addons first)"
        )

    if manifest.kernel_ready and not att.kernel_app_present:
        raise ResetGuardError(
            "live cluster attestation failed: spec.core.kernelReady is true, but Application/argocd/kernel was not found"
        )
    if manifest.kernel_ready and not att.kernel_input_present:
        raise ResetGuardError(
            "live cluster attestation failed: spec.core.kernelReady is true, but core/*-input ConfigMap (input.json) was not found"
        )
    if att.kernel_app_present:
        if att.kernel_app_typ == "prod" or att.kernel_app_typ not in NONPROD_TYPS:
            raise ResetGuardError(
                f"live cluster attestation refused fail-closed: Application/argocd/kernel attests installation.typ={att.kernel_app_typ!r}"
            )
        if att.kernel_app_typ != manifest.typ:
            raise ResetGuardError(
                f"live cluster attestation mismatch: Application/argocd/kernel typ={att.kernel_app_typ!r} != manifest typ={manifest.typ!r}"
            )
        if att.kernel_app_factory != manifest.factory or att.kernel_app_trust_domain != manifest.trust_domain:
            raise ResetGuardError(
                "live cluster attestation mismatch: Application/argocd/kernel factory or trustDomain does not match manifest"
            )
    if att.kernel_input_present:
        if att.kernel_input_typ == "prod" or att.kernel_input_typ not in NONPROD_TYPS:
            raise ResetGuardError(
                f"live cluster attestation refused fail-closed: kernel input.json attests installation_typ={att.kernel_input_typ!r}"
            )
        if att.kernel_input_typ != manifest.typ:
            raise ResetGuardError(
                f"live cluster attestation mismatch: kernel input.json typ={att.kernel_input_typ!r} != manifest typ={manifest.typ!r}"
            )
        expected_origin_base = f"{manifest.trust_domain}/{manifest.factory}/journal"
        expected_origins = {expected_origin_base}
        if att.kernel_input_generation:
            expected_origins.add(f"{expected_origin_base}/{att.kernel_input_generation}")
        if not att.kernel_input_origin or att.kernel_input_origin not in expected_origins:
            raise ResetGuardError(
                f"live cluster attestation mismatch: kernel input.json origin {att.kernel_input_origin!r} "
                f"does not match expected {expected_origin_base!r} (or {expected_origin_base}/<gen-NNNN>)"
            )

    next_n = parse_generation(next_generation, allow_none=False, label="--next-generation")
    manifest_n = parse_generation(manifest.current_generation, allow_none=True, label="manifest spec.core.generation")
    host_n = parse_generation(att.host_generation, allow_none=True, label="live Application/host generation")
    kernel_app_n = parse_generation(att.kernel_app_generation, allow_none=True, label="live Application/kernel generation")
    kernel_in_n = parse_generation(att.kernel_input_generation, allow_none=True, label="live kernel input.json generation")

    if phase in ("all", "prepare"):
        highest_existing = max(manifest_n, host_n, kernel_app_n, kernel_in_n)
        expected_next = highest_existing + 1
        if expected_next > 9999:
            raise ResetGuardError("generation high-water mark gen-9999 reached; rebuild the non-prod installation")
        if next_n != expected_next:
            raise ResetGuardError(
                f"--next-generation {next_generation!r} (ordinal {next_n}) must equal highest existing generation + 1 "
                f"(expected gen-{expected_next:04d}; manifest={manifest.current_generation!r}, "
                f"host={att.host_generation!r}, kernelApp={att.kernel_app_generation!r}, "
                f"kernelInput={att.kernel_input_generation!r}); strict +1 monotonic increment is required to prevent "
                "S3 WORM Object-Lock and D17 equivocation collisions"
            )
    elif phase == "reconcile":
        if manifest.current_generation != next_generation:
            raise ResetGuardError(
                f"--phase reconcile requires manifest spec.core.generation to equal {next_generation!r} "
                f"(got {manifest.current_generation!r})"
            )
        if att.host_generation != next_generation:
            raise ResetGuardError(
                f"--phase reconcile refused fail-closed: live Application/argocd/host still carries generation "
                f"{att.host_generation!r} instead of {next_generation!r}; apply "
                f"`TG_FILTER=./infra/cell-addons make ausrollen INSTALLATION={manifest.name}` before reconciling"
            )
        if kernel_app_n > next_n or kernel_in_n > next_n:
            raise ResetGuardError(
                f"--phase reconcile refused fail-closed: live kernel already runs a newer generation than {next_generation!r} "
                f"(kernelApp={att.kernel_app_generation!r}, kernelInput={att.kernel_input_generation!r})"
            )
        # Bind reconcile to a prior prepare (or an interrupted reconcile resume before post-bootstrap input.json convergence).
        prepared_or_resuming = (
            att.host_sync_automated is False
            or att.kernel_app_sync_automated is False
            or att.kernel_replicas == 0
            or (att.kernel_app_generation == next_generation and att.kernel_input_generation != next_generation)
        )
        if not prepared_or_resuming:
            raise ResetGuardError(
                "--phase reconcile refused fail-closed: cluster does not show an active --phase prepare state "
                "(Application/host and Application/kernel are both unpaused, nexus-kernel replicas != 0, and "
                f"core/*-input already converged to {next_generation!r}); run --phase prepare first"
            )
    else:
        raise ResetGuardError(f"unsupported phase {phase!r}")

    return {
        "installation": att.host_name,
        "account": att.host_account,
        "region": att.host_region,
        "trustDomain": att.host_trust_domain,
        "typ": att.host_typ,
        "datenklasse": att.host_datenklasse,
        "lebensdauer": att.host_lebensdauer,
        "allowCellReset": att.host_allow_cell_reset,
        "hostGeneration": att.host_generation,
        "kernelAppGeneration": att.kernel_app_generation,
        "kernelInputGeneration": att.kernel_input_generation,
        "hostSyncAutomated": att.host_sync_automated,
        "kernelAppSyncAutomated": att.kernel_app_sync_automated,
        "kernelReplicas": att.kernel_replicas,
    }


def validate_generation_without_cluster(
    manifest: ManifestSummary,
    *,
    next_generation: str,
    phase: str,
) -> dict[str, Any]:
    """Validate strictly step-by-one monotonic generation progression from the manifest alone (offline --dry-run)."""
    next_n = parse_generation(next_generation, allow_none=False, label="--next-generation")
    manifest_n = parse_generation(manifest.current_generation, allow_none=True, label="manifest spec.core.generation")
    if phase in ("all", "prepare"):
        expected_next = manifest_n + 1
        if expected_next > 9999:
            raise ResetGuardError("generation high-water mark gen-9999 reached; rebuild the non-prod installation")
        if next_n != expected_next:
            raise ResetGuardError(
                f"--next-generation {next_generation!r} (ordinal {next_n}) must equal current manifest generation + 1 "
                f"(expected gen-{expected_next:04d}, current={manifest.current_generation!r})"
            )
    elif phase == "reconcile":
        if manifest.current_generation != next_generation:
            raise ResetGuardError(
                f"--phase reconcile requires manifest spec.core.generation == {next_generation!r} "
                f"(got {manifest.current_generation!r})"
            )
    else:
        raise ResetGuardError(f"unsupported phase {phase!r}")
    return {
        "currentGeneration": manifest.current_generation,
        "nextGeneration": next_generation,
        "currentOrdinal": manifest_n,
        "nextOrdinal": next_n,
    }


def _normalize_group_path(path: str) -> str:
    return "/" + "/".join(seg for seg in path.strip().split("/") if seg)


def classify_keycloak_groups(
    groups_tree: list[dict[str, Any]],
    *,
    factory: str,
) -> dict[str, list[dict[str, str]]]:
    """Classify Keycloak realm groups into explicitly preserved vs pruned non-platform /{factory}/{stream}/* subgroups.

    Strictly preserves every OpenTofu-managed platform group:
      - `/forgejo` and any descendants under `/forgejo/*`
      - `/{factory}` (ebene1) and `/{factory}/{stream}` (ebene2)
      - platform leaves `/{factory}/{stream}/{admin,gitops,lead}` (and any descendants)
      - any top-level group outside `/{factory}` (fail-closed)
    Marks for prune ONLY runtime-created non-platform subgroups at `/{factory}/{stream}/<role>` (where <role> not in
    admin/gitops/lead) and any nested descendants beneath them, ordered deepest-first for deterministic deletion.
    """
    preserve: list[dict[str, str]] = []
    prune: list[dict[str, str]] = []

    def walk(nodes: list[dict[str, Any]], parent_path: str = "") -> None:
        for node in nodes:
            if not isinstance(node, dict):
                continue
            gid = str(node.get("id") or "")
            gname = str(node.get("name") or "")
            raw_path = node.get("path")
            if isinstance(raw_path, str) and raw_path.strip():
                path = _normalize_group_path(raw_path)
            else:
                path = _normalize_group_path(f"{parent_path}/{gname}")
            segs = [s for s in path.split("/") if s]
            children = node.get("subGroups") if isinstance(node.get("subGroups"), list) else []

            if not segs:
                continue
            top = segs[0]
            if top in PROTECTED_TOP_LEVEL_GROUPS:
                preserve.append({"id": gid, "path": path, "reason": "protected-platform-root"})
                walk(children, path)
                continue
            if top != factory:
                preserve.append({"id": gid, "path": path, "reason": "outside-factory-root"})
                walk(children, path)
                continue
            if len(segs) == 1:
                preserve.append({"id": gid, "path": path, "reason": "factory-root-ebene1"})
                walk(children, path)
                continue
            if len(segs) == 2:
                preserve.append({"id": gid, "path": path, "reason": "stream-root-ebene2"})
                walk(children, path)
                continue
            leaf = segs[2]
            if leaf in PLATFORM_LEAF_ROLES:
                preserve.append({"id": gid, "path": path, "reason": "platform-leaf-role"})
                walk(children, path)
                continue

            walk(children, path)
            prune.append({"id": gid, "path": path, "reason": "non-platform-stream-subgroup"})

    walk(groups_tree)
    preserve.sort(key=lambda item: item["path"])
    prune.sort(key=lambda item: (-item["path"].count("/"), item["path"]))
    return {"preserve": preserve, "prune": prune}


def _attr_is_truthy(attrs: dict[str, Any], *keys: str) -> bool:
    for key in keys:
        val = attrs.get(key)
        vals = val if isinstance(val, list) else ([val] if val is not None else [])
        for item in vals:
            if isinstance(item, bool) and item:
                return True
            if isinstance(item, str) and item.strip().lower() in TRUTHY_ATTRS:
                return True
    return False


def _attr_contains(attrs: dict[str, Any], key: str, allowed: frozenset[str]) -> bool:
    val = attrs.get(key)
    vals = val if isinstance(val, list) else ([val] if val is not None else [])
    return any(isinstance(item, str) and item.strip().lower() in allowed for item in vals)


def classify_keycloak_users(
    users: list[dict[str, Any]],
    user_groups_by_id: dict[str, list[str]],
    *,
    factory: str,
    probe_user: str | None = None,
    synthetic_prefixes: tuple[str, ...] = DEFAULT_SYNTHETIC_USER_PREFIXES,
    preserve_users: tuple[str, ...] = (),
) -> dict[str, list[dict[str, str]]]:
    """Classify Keycloak realm users fail-closed.

    Preserves all OpenTofu-managed users (`probeUser`, service accounts), reserved admin accounts, permanent-tagged
    users, members of `/forgejo` or platform `admin`/`gitops`/`lead` groups, and unclassified human operators.
    Prunes ONLY explicitly synthetic-attributed non-permanent users (or explicitly passed `--synthetic-user-prefix`).
    """
    preserve: list[dict[str, str]] = []
    prune: list[dict[str, str]] = []
    unclassified_preserved: list[dict[str, str]] = []
    explicit_preserve = {u.lower() for u in preserve_users if isinstance(u, str) and u}

    for user in users:
        if not isinstance(user, dict):
            continue
        uid = str(user.get("id") or "")
        username = str(user.get("username") or "")
        uname_low = username.lower()
        attrs = user.get("attributes") if isinstance(user.get("attributes"), dict) else {}
        groups = [_normalize_group_path(g) for g in (user_groups_by_id.get(uid) or []) if isinstance(g, str) and g.strip()]

        if user.get("serviceAccountClientId") or uname_low.startswith("service-account-"):
            preserve.append({"id": uid, "username": username, "reason": "service-account"})
            continue
        if probe_user is not None and username == probe_user:
            preserve.append({"id": uid, "username": username, "reason": "opentofu-managed-probe-user"})
            continue
        if uname_low in RESERVED_USERNAMES or uname_low in explicit_preserve:
            preserve.append({"id": uid, "username": username, "reason": "reserved-or-explicit-preserve"})
            continue
        if _attr_is_truthy(attrs, "nexus.permanent", "permanent"):
            preserve.append({"id": uid, "username": username, "reason": "permanent-attribute"})
            continue

        in_protected_group = False
        for gpath in groups:
            segs = [s for s in gpath.split("/") if s]
            if segs and segs[0] in PROTECTED_TOP_LEVEL_GROUPS:
                in_protected_group = True
                break
            if len(segs) >= 3 and segs[0] == factory and segs[2] in PLATFORM_LEAF_ROLES:
                in_protected_group = True
                break
        if in_protected_group:
            preserve.append({"id": uid, "username": username, "reason": "platform-or-forgejo-group-member"})
            continue

        is_synthetic = (
            _attr_is_truthy(attrs, "nexus.synthetic", "synthetic")
            or _attr_contains(attrs, "nexus.managed-by", frozenset({"synthetic-seed", "nonprod-seed"}))
            or _attr_contains(attrs, "managed_by", frozenset({"synthetic-seed", "nonprod-seed"}))
            or any(uname_low.startswith(pfx.lower()) for pfx in synthetic_prefixes if pfx)
        )
        if is_synthetic:
            prune.append({"id": uid, "username": username, "reason": "non-permanent-synthetic-user"})
        else:
            unclassified_preserved.append(
                {"id": uid, "username": username, "reason": "unclassified-human-preserved-fail-closed"}
            )

    preserve.sort(key=lambda item: item["username"])
    prune.sort(key=lambda item: item["username"])
    unclassified_preserved.sort(key=lambda item: item["username"])
    return {
        "preserve": preserve,
        "prune": prune,
        "unclassified_preserved": unclassified_preserved,
    }


def load_pinned_postgres_image(zentrale_values_path: pathlib.Path = DEFAULT_ZENTRALE_VALUES) -> str:
    """Read the digest-pinned PostgreSQL image reference from infra/zentrale/values.yaml."""
    if not zentrale_values_path.is_file():
        raise ResetGuardError(f"missing {zentrale_values_path}")
    try:
        doc = yaml.safe_load(zentrale_values_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ResetGuardError(f"cannot read {zentrale_values_path}: {exc}") from exc
    img = (doc.get("images") or {}).get("postgres") if isinstance(doc, dict) and isinstance(doc.get("images"), dict) else None
    if not isinstance(img, str) or not POSTGRES_IMAGE_RE.fullmatch(img):
        raise ResetGuardError(f"invalid pinned images.postgres in {zentrale_values_path}: {img!r}")
    return img


def build_reset_databases_sql(*, include_enterprise: bool) -> str:
    """Return strictly static, domain-neutral SQL dropping only kern (and optionally enterprise) with WITH (FORCE)."""
    lines = [
        "-- Ephemeral non-prod full-cell drop SQL (Issue #175).",
        "-- Strictly targets logical database kern (and enterprise when schema-pg-rds is declared).",
        "-- Never touches keycloak, forgejo, rule_store, or postgres.",
        r"\set ON_ERROR_STOP on",
        "DO $guard$",
        "BEGIN",
        "    IF current_database() <> 'postgres' THEN",
        "        RAISE EXCEPTION 'nonprod reset SQL must run connected to database postgres';",
        "    END IF;",
        "END",
        "$guard$;",
        r"SELECT 'GRANT kern_owner TO CURRENT_USER' WHERE EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'kern_owner') \gexec",
        r"SELECT 'REVOKE CONNECT ON DATABASE kern FROM PUBLIC, kern_node' WHERE EXISTS (SELECT 1 FROM pg_database WHERE datname = 'kern') AND EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'kern_node') \gexec",
        "DROP DATABASE IF EXISTS kern WITH (FORCE);",
    ]
    if include_enterprise:
        lines.extend(
            [
                r"SELECT 'GRANT enterprise_owner TO CURRENT_USER' WHERE EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'enterprise_owner') \gexec",
                r"SELECT 'REVOKE CONNECT ON DATABASE enterprise FROM PUBLIC, enterprise_api, catalog_writer' WHERE EXISTS (SELECT 1 FROM pg_database WHERE datname = 'enterprise') AND EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'enterprise_api') AND EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'catalog_writer') \gexec",
                "DROP DATABASE IF EXISTS enterprise WITH (FORCE);",
            ]
        )
    return "\n".join(lines) + "\n"


def build_zentrale_db_reset_manifests(
    manifest: ManifestSummary,
    *,
    next_generation: str,
    rds_host: str,
    master_secret_arn: str,
    mode: str = "drop",
    ca_pem: str | None = None,
    postgres_image: str | None = None,
    bootstrap_kern_sql: str | None = None,
    bootstrap_enterprise_sql: str | None = None,
) -> list[dict[str, Any]]:
    """Build ephemeral namespace-zentrale manifests for Step 4a (`mode='drop'`) or Step 4b (`mode='bootstrap'`).

    RDS master credentials NEVER leave namespace zentrale: ESO's zentrale SecretStore fetches masterSecretARN into an
    ephemeral Owner/Delete Secret mounted read-only (0440) inside the PSS-restricted Job pod, and callers delete and
    verify removal of every object (and every target Secret) in `finally`.
    """
    if mode not in ("drop", "bootstrap"):
        raise ResetGuardError(f"unsupported DB Job mode {mode!r} (expected 'drop' or 'bootstrap')")
    parse_generation(next_generation, allow_none=False, label="next_generation")
    if manifest.typ == "prod" or manifest.typ not in NONPROD_TYPS:
        raise ResetGuardError("refused fail-closed: cannot build DB reset manifests for prod")
    if manifest.datenklasse != "synthetisch":
        raise ResetGuardError("refused fail-closed: DB reset manifests require datenklasse == 'synthetisch'")

    host_match = RDS_HOST_RE.fullmatch(rds_host or "")
    if not host_match or host_match.group(1) != manifest.region:
        raise ResetGuardError(f"rds_host {rds_host!r} is not a valid RDS endpoint in region {manifest.region!r}")
    arn_match = MASTER_SECRET_ARN_RE.fullmatch(master_secret_arn or "")
    if not arn_match or arn_match.group(1) != manifest.region or arn_match.group(2) != manifest.account:
        raise ResetGuardError(
            f"master_secret_arn {master_secret_arn!r} is not a valid RDS-managed master secret ARN for "
            f"account {manifest.account!r} / region {manifest.region!r}"
        )

    ca_text = ca_pem if ca_pem is not None else (DEFAULT_RDS_CA_DIR / f"{manifest.region}-bundle.pem").read_text(encoding="utf-8")
    if not CERT_PEM_RE.fullmatch(ca_text):
        raise ResetGuardError("RDS CA bundle must hold PEM certificates only")

    pg_img_rel = postgres_image if postgres_image is not None else load_pinned_postgres_image()
    if not POSTGRES_IMAGE_RE.fullmatch(pg_img_rel):
        raise ResetGuardError(f"invalid digest-pinned postgres image {pg_img_rel!r}")
    pg_full_image = f"{manifest.registry_base}/spiegel/{pg_img_rel}"

    has_enterprise = manifest.enterprise_adapter_name is not None
    prefix = f"nonprod-{mode}-{next_generation}"
    labels = {
        "app.kubernetes.io/name": "nonprod-db-reset",
        "app.kubernetes.io/instance": prefix,
        "fabrik.example.org/installation": manifest.name,
        "fabrik.example.org/factory": manifest.factory,
        "fabrik.example.org/stream": "plattform",
        "fabrik.example.org/task": "t-175-nonprod-reset",
        "fabrik.example.org/agent": "bootstrap",
    }

    role_entries: list[tuple[str, str]] = []
    cm_data: dict[str, str] = {"ca.crt": ca_text}

    if mode == "drop":
        cm_data["reset-dbs.sql"] = build_reset_databases_sql(include_enterprise=has_enterprise)
        script = (
            "set -euo pipefail\n"
            "umask 077\n"
            "r=/run/nonprod-reset\n"
            f"host={rds_host}\n"
            "maskiert() { sed 's/[\\\\:]/\\\\&/g' \"$1\"; }\n"
            "printf '%s:5432:postgres:%s:%s\\n' \"$host\" \"$(maskiert \"$r/master/username\")\" \"$(maskiert \"$r/master/password\")\" >/tmp/pgpass\n"
            'export PGPASSFILE=/tmp/pgpass PGSSLMODE=verify-full PGSSLROOTCERT="$r/sql/ca.crt" PGCONNECT_TIMEOUT=10\n'
            'for i in $(seq 30); do pg_isready -q -h "$host" -p 5432 -d postgres && break; [ "$i" -lt 30 ] || exit 1; sleep 5; done\n'
            'psql -X -q -v ON_ERROR_STOP=1 -h "$host" -p 5432 -d postgres -U "$(cat "$r/master/username")" -f "$r/sql/reset-dbs.sql"\n'
            "echo 'nonprod-db-drop ok'\n"
        )
    else:
        kern_sql = bootstrap_kern_sql if bootstrap_kern_sql is not None else DEFAULT_BOOTSTRAP_KERN_SQL.read_text(encoding="utf-8")
        cm_data["bootstrap-kern.sql"] = kern_sql
        secret_prefix_base = f"fabrik/{manifest.factory}/{manifest.name}"
        role_entries.extend(
            [
                ("kern-owner", f"{secret_prefix_base}/core/kern-migration-db"),
                ("kern-node", f"{secret_prefix_base}/core/kern-node-db"),
            ]
        )
        pgpass_extra = ""
        ent_step = ""
        if has_enterprise:
            assert manifest.enterprise_adapter_name is not None
            ent_sql = (
                bootstrap_enterprise_sql
                if bootstrap_enterprise_sql is not None
                else DEFAULT_BOOTSTRAP_ENTERPRISE_SQL.read_text(encoding="utf-8")
            )
            cm_data["bootstrap-enterprise.sql"] = ent_sql
            adapter_ns = f"adapter-{manifest.enterprise_adapter_name}"
            role_entries.extend(
                [
                    ("enterprise-owner", f"{secret_prefix_base}/{adapter_ns}/enterprise-owner-db"),
                    ("enterprise-api", f"{secret_prefix_base}/{adapter_ns}/enterprise-api-db"),
                    ("catalog-writer", f"{secret_prefix_base}/{adapter_ns}/catalog-writer-db"),
                ]
            )
            pgpass_extra = (
                "\nprintf '%s:5432:enterprise:%s:%s\\n' \"$host\" "
                '"$(maskiert "$r/master/username")" "$(maskiert "$r/master/password")" >>/tmp/pgpass'
            )
            ent_step = (
                "\nfor rolle in enterprise-owner enterprise-api catalog-writer; do\n"
                "  printf '%s\\n%s\\n' \"$(cat \"$r/$rolle/password\")\" \"$(cat \"$r/$rolle/password\")\"\n"
                'done | psql -X -q -v ON_ERROR_STOP=1 -h "$host" -p 5432 -d postgres -U "$(cat "$r/master/username")" '
                '-f "$r/sql/bootstrap-enterprise.sql"'
            )
        script = (
            "set -euo pipefail\n"
            "umask 077\n"
            "r=/run/nonprod-reset\n"
            f"host={rds_host}\n"
            "maskiert() { sed 's/[\\\\:]/\\\\&/g' \"$1\"; }\n"
            "printf '%s:5432:postgres:%s:%s\\n' \"$host\" \"$(maskiert \"$r/master/username\")\" \"$(maskiert \"$r/master/password\")\" >/tmp/pgpass"
            f"{pgpass_extra}\n"
            'export PGPASSFILE=/tmp/pgpass PGSSLMODE=verify-full PGSSLROOTCERT="$r/sql/ca.crt" PGCONNECT_TIMEOUT=10\n'
            'for i in $(seq 30); do pg_isready -q -h "$host" -p 5432 -d postgres && break; [ "$i" -lt 30 ] || exit 1; sleep 5; done\n'
            "for rolle in kern-owner kern-node; do\n"
            "  printf '%s\\n%s\\n' \"$(cat \"$r/$rolle/password\")\" \"$(cat \"$r/$rolle/password\")\"\n"
            'done | psql -X -q -v ON_ERROR_STOP=1 -h "$host" -p 5432 -d postgres -U "$(cat "$r/master/username")" -f "$r/sql/bootstrap-kern.sql"'
            f"{ent_step}\n"
            "echo 'nonprod-db-bootstrap ok'\n"
        )

    objects: list[dict[str, Any]] = [
        {
            "apiVersion": "networking.k8s.io/v1",
            "kind": "NetworkPolicy",
            "metadata": {"name": prefix, "namespace": "zentrale", "labels": labels},
            "spec": {
                "podSelector": {"matchLabels": {"app.kubernetes.io/name": "nonprod-db-reset", "app.kubernetes.io/instance": prefix}},
                "policyTypes": ["Ingress", "Egress"],
                "ingress": [],
                "egress": [
                    {
                        "to": [{"ipBlock": {"cidr": manifest.vpc_cidr}}],
                        "ports": [{"protocol": "TCP", "port": 5432}],
                    },
                    {
                        "to": [
                            {
                                "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "kube-system"}},
                                "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}},
                            }
                        ],
                        "ports": [{"protocol": "UDP", "port": 53}, {"protocol": "TCP", "port": 53}],
                    },
                ],
            },
        },
        {
            "apiVersion": "external-secrets.io/v1",
            "kind": "ExternalSecret",
            "metadata": {"name": f"{prefix}-master", "namespace": "zentrale", "labels": labels},
            "spec": {
                "refreshInterval": "0s",
                "secretStoreRef": {"kind": "SecretStore", "name": "secrets-manager"},
                "target": {"name": f"{prefix}-master", "creationPolicy": "Owner", "deletionPolicy": "Delete"},
                "data": [
                    {"secretKey": "username", "remoteRef": {"key": master_secret_arn, "property": "username"}},
                    {"secretKey": "password", "remoteRef": {"key": master_secret_arn, "property": "password"}},
                ],
            },
        },
    ]

    for role_slug, remote_key in role_entries:
        objects.append(
            {
                "apiVersion": "external-secrets.io/v1",
                "kind": "ExternalSecret",
                "metadata": {"name": f"{prefix}-{role_slug}", "namespace": "zentrale", "labels": labels},
                "spec": {
                    "refreshInterval": "0s",
                    "secretStoreRef": {"kind": "SecretStore", "name": "secrets-manager"},
                    "target": {"name": f"{prefix}-{role_slug}", "creationPolicy": "Owner", "deletionPolicy": "Delete"},
                    "data": [{"secretKey": "password", "remoteRef": {"key": remote_key, "property": "password"}}],
                },
            }
        )

    objects.append(
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {"name": f"{prefix}-sql", "namespace": "zentrale", "labels": labels},
            "immutable": True,
            "data": cm_data,
        }
    )

    volume_mounts = [
        {"name": "sql", "mountPath": "/run/nonprod-reset/sql", "readOnly": True},
        {"name": "master", "mountPath": "/run/nonprod-reset/master", "readOnly": True},
    ]
    volumes: list[dict[str, Any]] = [
        {"name": "sql", "configMap": {"name": f"{prefix}-sql", "defaultMode": 0o444}},
        {
            "name": "master",
            "secret": {
                "secretName": f"{prefix}-master",
                "defaultMode": 0o440,
                "items": [{"key": "username", "path": "username"}, {"key": "password", "path": "password"}],
            },
        },
    ]
    for role_slug, _ in role_entries:
        volume_mounts.append({"name": role_slug, "mountPath": f"/run/nonprod-reset/{role_slug}", "readOnly": True})
        volumes.append(
            {
                "name": role_slug,
                "secret": {
                    "secretName": f"{prefix}-{role_slug}",
                    "defaultMode": 0o440,
                    "items": [{"key": "password", "path": "password"}],
                },
            }
        )
    volume_mounts.append({"name": "tmp", "mountPath": "/tmp"})
    volumes.append({"name": "tmp", "emptyDir": {"medium": "Memory", "sizeLimit": "1Mi"}})

    objects.append(
        {
            "apiVersion": "batch/v1",
            "kind": "Job",
            "metadata": {"name": prefix, "namespace": "zentrale", "labels": labels},
            "spec": {
                "backoffLimit": 1,
                "activeDeadlineSeconds": 600,
                "ttlSecondsAfterFinished": 300,
                "template": {
                    "metadata": {"labels": labels},
                    "spec": {
                        "automountServiceAccountToken": False,
                        "enableServiceLinks": False,
                        "restartPolicy": "Never",
                        "nodeSelector": {
                            "kubernetes.io/arch": "arm64",
                            "eks.amazonaws.com/nodegroup": "system-ondemand",
                        },
                        "securityContext": {
                            "runAsNonRoot": True,
                            "runAsUser": 26,
                            "runAsGroup": 26,
                            "fsGroup": 26,
                            "seccompProfile": {"type": "RuntimeDefault"},
                        },
                        "containers": [
                            {
                                "name": f"{mode}-dbs",
                                "image": pg_full_image,
                                "command": ["/bin/bash", "-c"],
                                "args": [script],
                                "resources": {"requests": {"cpu": "10m", "memory": "32Mi"}, "limits": {"memory": "64Mi"}},
                                "securityContext": {
                                    "allowPrivilegeEscalation": False,
                                    "readOnlyRootFilesystem": True,
                                    "capabilities": {"drop": ["ALL"]},
                                },
                                "volumeMounts": volume_mounts,
                            }
                        ],
                        "volumes": volumes,
                    },
                },
            },
        }
    )
    return objects


def _validate_https_url(url: str, *, allowed_hosts: frozenset[str], label: str) -> str:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.hostname not in allowed_hosts:
        raise ResetGuardError(
            f"{label} ({url!r}) must use https:// targeting one of {sorted(allowed_hosts)}"
        )
    if parsed.username or parsed.password:
        raise ResetGuardError(f"{label} must not embed credentials in URL")
    return url.rstrip("/")


class KubectlRunner:
    """Thin context-bound kubectl wrapper; never uses ambient context without explicit --kube-context."""

    def __init__(
        self,
        *,
        context: str,
        kubeconfig: str | None = None,
        kubectl_bin: str = "kubectl",
        exec_fn: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    ) -> None:
        if not isinstance(context, str) or not KUBE_CONTEXT_RE.fullmatch(context):
            raise ResetGuardError(f"invalid --kube-context {context!r}")
        self.context = context
        self.kubeconfig = kubeconfig
        self.kubectl_bin = kubectl_bin
        self._exec = exec_fn

    def _base_cmd(self) -> list[str]:
        cmd = [self.kubectl_bin]
        if self.kubeconfig:
            cmd.extend(["--kubeconfig", self.kubeconfig])
        cmd.extend(["--context", self.context])
        return cmd

    def run(self, args: list[str], *, stdin_text: str | None = None, check: bool = True) -> subprocess.CompletedProcess[str]:
        cmd = self._base_cmd() + args
        try:
            proc = self._exec(cmd, input=stdin_text, capture_output=True, text=True, check=False)
        except OSError as exc:
            raise ResetExecutionError(f"failed to invoke {self.kubectl_bin}: {exc}") from exc
        if check and proc.returncode != 0:
            raise ResetExecutionError(f"kubectl {' '.join(args)} failed (exit {proc.returncode}): {proc.stderr.strip()}")
        return proc

    def get_json(self, args: list[str], *, allow_not_found: bool = False) -> dict[str, Any] | None:
        proc = self.run(args + ["-o", "json"], check=False)
        if proc.returncode != 0:
            if allow_not_found and "NotFound" in (proc.stderr + proc.stdout):
                return None
            raise ResetExecutionError(f"kubectl {' '.join(args)} failed (exit {proc.returncode}): {proc.stderr.strip()}")
        try:
            doc = json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            raise ResetExecutionError(f"kubectl returned invalid JSON for {' '.join(args)}: {exc}") from exc
        return doc if isinstance(doc, dict) else None


class KeycloakAdminClient:
    """Stdlib HTTPS Keycloak 26.8.2 Admin REST API client with strict TLS CA, no redirects, and 401/TTL token refresh."""

    def __init__(
        self,
        *,
        base_url: str,
        realm: str,
        ca_file: pathlib.Path,
        username: str,
        password: str,
        opener: urllib.request.OpenerDirector | None = None,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.base_url = _validate_https_url(base_url, allowed_hosts=ALLOWED_KEYCLOAK_HOSTS, label="--keycloak-url")
        if not REALM_RE.fullmatch(realm):
            raise ResetGuardError(f"invalid Keycloak realm {realm!r}")
        if not ca_file.is_file():
            raise ResetGuardError(f"Keycloak CA file not found: {ca_file}")
        self.realm = realm
        self._username = username
        self._password = password
        self._clock = clock_fn
        ctx = ssl.create_default_context(cafile=str(ca_file))
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        self._opener = (
            opener
            if opener is not None
            else urllib.request.build_opener(_NoRedirectHandler(), urllib.request.HTTPSHandler(context=ctx))
        )
        self._token: str | None = None
        self._token_expires_at: float = 0.0

    def _authenticate(self, *, force: bool = False) -> str:
        now = self._clock()
        if not force and self._token and now < self._token_expires_at:
            return self._token
        body = urllib.parse.urlencode(
            {
                "grant_type": "password",
                "client_id": "admin-cli",
                "username": self._username,
                "password": self._password,
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/realms/master/protocol/openid-connect/token",
            data=body,
            method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        try:
            with self._opener.open(req, timeout=30) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            raise ResetExecutionError(f"Keycloak admin authentication failed: {type(exc).__name__}") from exc
        token = payload.get("access_token") if isinstance(payload, dict) else None
        if not isinstance(token, str) or not token:
            raise ResetExecutionError("Keycloak admin token response omitted access_token")
        raw_ttl = payload.get("expires_in")
        ttl_s = int(raw_ttl) if isinstance(raw_ttl, (int, float)) and raw_ttl > 0 else 60
        # Refresh 15 s before expiry (min 5 s so a short-lived master realm token refreshes safely mid-prune).
        self._token = token
        self._token_expires_at = self._clock() + max(5.0, float(ttl_s) - 15.0)
        return token

    def _request_json(self, method: str, path: str, *, payload: dict[str, Any] | None = None) -> Any:
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        for attempt in range(2):
            token = self._authenticate(force=(attempt == 1))
            headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
            if data is not None:
                headers["Content-Type"] = "application/json"
            req = urllib.request.Request(f"{self.base_url}{path}", data=data, method=method, headers=headers)
            try:
                with self._opener.open(req, timeout=30) as resp:
                    raw = resp.read().decode("utf-8")
                    return json.loads(raw) if raw.strip() else None
            except urllib.error.HTTPError as exc:
                if exc.code == 401 and attempt == 0:
                    self._token = None
                    self._token_expires_at = 0.0
                    continue
                raise ResetExecutionError(f"Keycloak API {method} {path} failed with HTTP {exc.code}") from exc
            except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
                raise ResetExecutionError(f"Keycloak API {method} {path} failed: {type(exc).__name__}") from exc
        raise ResetExecutionError(f"Keycloak API {method} {path} failed after token refresh retry")

    def verify_realm_exists(self) -> None:
        doc = self._request_json("GET", f"/admin/realms/{self.realm}")
        if not isinstance(doc, dict) or doc.get("realm") != self.realm:
            raise ResetExecutionError(
                f"Keycloak target attestation failed: realm {self.realm!r} did not match response"
            )

    def logout_all_sessions(self) -> None:
        self._request_json("POST", f"/admin/realms/{self.realm}/logout-all")

    def list_all_users(self, *, page_size: int = 100) -> list[dict[str, Any]]:
        users: list[dict[str, Any]] = []
        first = 0
        while True:
            page = self._request_json("GET", f"/admin/realms/{self.realm}/users?first={first}&max={page_size}")
            if not isinstance(page, list) or not page:
                break
            users.extend(u for u in page if isinstance(u, dict))
            if len(page) < page_size:
                break
            first += page_size
        return users

    def list_user_groups(self, user_id: str) -> list[str]:
        groups = self._request_json("GET", f"/admin/realms/{self.realm}/users/{urllib.parse.quote(user_id, safe='')}/groups")
        if not isinstance(groups, list):
            return []
        return [str(g["path"]) for g in groups if isinstance(g, dict) and isinstance(g.get("path"), str)]

    def delete_user(self, user_id: str) -> None:
        self._request_json("DELETE", f"/admin/realms/{self.realm}/users/{urllib.parse.quote(user_id, safe='')}")

    def _list_group_children(self, group_id: str, *, page_size: int = 100) -> list[dict[str, Any]]:
        children: list[dict[str, Any]] = []
        first = 0
        while True:
            page = self._request_json(
                "GET",
                f"/admin/realms/{self.realm}/groups/{urllib.parse.quote(group_id, safe='')}/children?first={first}&max={page_size}&briefRepresentation=false",
            )
            if not isinstance(page, list) or not page:
                break
            for child in page:
                if isinstance(child, dict):
                    cid = child.get("id")
                    if isinstance(cid, str) and cid and int(child.get("subGroupCount") or 0) > 0:
                        child = dict(child)
                        child["subGroups"] = self._list_group_children(cid, page_size=page_size)
                    children.append(child)
            if len(page) < page_size:
                break
            first += page_size
        return children

    def list_group_tree(self, *, page_size: int = 100) -> list[dict[str, Any]]:
        roots: list[dict[str, Any]] = []
        first = 0
        while True:
            page = self._request_json(
                "GET",
                f"/admin/realms/{self.realm}/groups?first={first}&max={page_size}&briefRepresentation=false",
            )
            if not isinstance(page, list) or not page:
                break
            for root in page:
                if isinstance(root, dict):
                    rid = root.get("id")
                    if isinstance(rid, str) and rid and int(root.get("subGroupCount") or 0) > 0:
                        root = dict(root)
                        root["subGroups"] = self._list_group_children(rid, page_size=page_size)
                    roots.append(root)
            if len(page) < page_size:
                break
            first += page_size
        return roots

    def delete_group(self, group_id: str) -> None:
        self._request_json("DELETE", f"/admin/realms/{self.realm}/groups/{urllib.parse.quote(group_id, safe='')}")


def _find_kernel_input_configmaps(kubectl: KubectlRunner) -> tuple[dict[str, Any] | None, dict[str, dict[str, Any]]]:
    """Fetch primary core/*-input ConfigMap (input.json or manifest.json) plus all sibling part ConfigMaps."""
    cm_list = kubectl.get_json(
        ["-n", "core", "get", "configmap", "-l", "app.kubernetes.io/name=nexus-kernel"],
        allow_not_found=True,
    )
    by_name: dict[str, dict[str, Any]] = {}
    primary: dict[str, Any] | None = None
    if isinstance(cm_list, dict) and isinstance(cm_list.get("items"), list):
        for item in cm_list["items"]:
            if not isinstance(item, dict):
                continue
            cname = (item.get("metadata") or {}).get("name")
            if isinstance(cname, str) and cname:
                by_name[cname] = item
            data = item.get("data")
            if isinstance(data, dict) and ("input.json" in data or "manifest.json" in data):
                primary = item
    return primary, by_name


def _get_kernel_deployment_replicas(kubectl: KubectlRunner) -> int | None:
    deps = kubectl.get_json(["-n", "core", "get", "deployments.apps", "-l", "app.kubernetes.io/name=nexus-kernel"], allow_not_found=True)
    items = (deps or {}).get("items") if isinstance(deps, dict) else None
    if not isinstance(items, list) or not items:
        return None
    reps: list[int] = []
    for item in items:
        if isinstance(item, dict):
            spec_rep = (item.get("spec") or {}).get("replicas")
            reps.append(int(spec_rep) if isinstance(spec_rep, int) else 1)
    return max(reps) if reps else None


def collect_live_cluster_attestation(kubectl: KubectlRunner) -> ClusterAttestation:
    """Fetch live Application/host, Application/kernel, core/*-input ConfigMap(s), and kernel replicas."""
    host_app = kubectl.get_json(["-n", "argocd", "get", "application.argoproj.io", "host"], allow_not_found=True)
    kernel_app = kubectl.get_json(["-n", "argocd", "get", "application.argoproj.io", "kernel"], allow_not_found=True)
    input_cm, input_parts = _find_kernel_input_configmaps(kubectl)
    kernel_replicas = _get_kernel_deployment_replicas(kubectl)
    return parse_cluster_attestation_objects(
        host_app,
        kernel_app,
        input_cm,
        kernel_replicas=kernel_replicas,
        kernel_input_parts=input_parts,
    )


def build_reset_plan(
    manifest: ManifestSummary,
    *,
    next_generation: str,
    phase: str,
    pin_ready: bool,
    pin_meta: dict[str, Any],
    attestation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Produce a deterministic, domain-neutral 5-step execution plan for non-prod full-cell reset."""
    target_dbs = ["kern"] + (["enterprise"] if manifest.enterprise_adapter_name else [])
    adapter_namespaces = [f"adapter-{a}" for a in manifest.declared_adapters]
    scheduler_namespaces = [f"scheduler-{s}" for s in manifest.active_schedulers]
    stream_namespaces = [f"stream-{s}" for s in manifest.declared_streams]
    enterprise_adapter_ns = f"adapter-{manifest.enterprise_adapter_name}" if manifest.enterprise_adapter_name else None

    wave2_mode = "skipped"
    if manifest.enterprise_adapter_name and manifest.enterprise_catalog_cm:
        wave2_mode = "legacy-catalog-sync" if manifest.enterprise_catalog_file else "directory-sync-bundles"

    steps = [
        {
            "step": 1,
            "id": "validate-generation",
            "summary": "Verify triple-gate (manifest + live cluster attestation) and strict +1 monotonic generation increment.",
            "currentGeneration": manifest.current_generation,
            "nextGeneration": next_generation,
            "pinGate": pin_meta,
            "wormSafety": "Strict +1 monotonic generation namespaces kernel chains so re-initializing kern never collides with S3 WORM Object Lock or D17 replay checks.",
        },
        {
            "step": 2,
            "id": "quiesce-kernel-scopes",
            "summary": "Quiesce kernel scopes (bereich.gestoppt), pause Argo CD sync, and scale down writers & Streams.",
            "scopeQuiesce": {
                "event": "bereich.gestoppt",
                "operatorCall": "stop",
                "objectType": manifest.factory,
                "note": "Invoke operator API `stop` (objectType=<factory>) over verified cluster-FQDN HTTPS when --kernel-api-url is set, then pause Argo CD automated sync and scale writers to 0.",
            },
            "pauseArgoApplications": sorted(
                ["host", "kernel", "installation"]
                + [f"adapter-{a}" for a in manifest.declared_adapters]
                + [f"scheduler-{s}" for s in manifest.active_schedulers]
                + [f"stream-{s}" for s in manifest.declared_streams]
            ),
            "scaleDownNamespaces": {
                "core": ["app.kubernetes.io/name=nexus-kernel", "app.kubernetes.io/name=pgbouncer-journal"],
                "adapters": adapter_namespaces,
                "schedulers": scheduler_namespaces,
                "streams": stream_namespaces,
                "controller": manifest.controller_namespace,
            },
        },
        {
            "step": 3,
            "id": "prune-keycloak",
            "summary": "Revoke all active realm sessions and prune non-permanent synthetic users and non-platform subgroups.",
            "realm": manifest.realm,
            "groupScheme": manifest.group_scheme,
            "revokeSessionsEndpoint": f"/admin/realms/{manifest.realm}/logout-all",
            "tokenLifetimeNote": "Keycloak /logout-all revokes all refresh/SSO sessions immediately; previously minted access tokens expire within the realm's 15-minute access token lifespan while writers remain quiesced.",
            "preservedGroups": [
                "/forgejo",
                f"/{manifest.factory}",
                f"/{manifest.factory}/<stream>",
                f"/{manifest.factory}/<stream>/admin",
                f"/{manifest.factory}/<stream>/gitops",
                f"/{manifest.factory}/<stream>/lead",
            ],
            "prunedGroupPattern": f"/{manifest.factory}/<stream>/<non-platform-role>",
            "preservedUsers": "service accounts, OpenTofu-managed probeUser, reserved admins, permanent-tagged users, /forgejo & platform-role members, and unclassified human operators (fail-closed; attribute-only pruning by default)",
        },
        {
            "step": 4,
            "id": "recreate-databases",
            "summary": "Drop kern (+ enterprise) WITH (FORCE) in prepare; bootstrap strictly inside namespace zentrale in reconcile ONLY after kernel attests next_generation.",
            "namespace": "zentrale",
            "prepareAction": "Drop target databases with WITH (FORCE) so kern stays unconnectable during the gap between prepare and reconcile.",
            "reconcileAction": "Run verbatim bootstrap-kern.sql (+ bootstrap-enterprise.sql) AFTER Application/kernel attests next_generation with zero running kernel pods, then verify post-bootstrap core/*-input convergence.",
            "targetDatabases": target_dbs,
            "preservedDatabases": ["keycloak", "forgejo", "rule_store", "postgres"],
            "credentialBoundary": "RDS master secret stays strictly inside namespace zentrale via SecretStore/secrets-manager with verified cleanup in finally.",
            "bootstrapScripts": ["infra/datenbank/bootstrap-kern.sql"]
            + (["infra/datenbank/bootstrap-enterprise.sql"] if manifest.enterprise_adapter_name else []),
        },
        {
            "step": 5,
            "id": "reconcile-next-generation",
            "summary": "Update spec.core.generation, apply infra/cell-addons, resume host -> verify Application/kernel next_generation (0 pods) -> bootstrap DBs -> verify core/*-input & resume installation -> verify Wave-1/Wave-2 & rollouts.",
            "manifestUpdate": {
                "field": "spec.core.generation",
                "value": next_generation,
                "applyCommand": f"TG_FILTER=./infra/cell-addons make ausrollen INSTALLATION={manifest.name}",
            },
            "enterpriseAdapter": {
                "namespace": enterprise_adapter_ns,
                "wave1SchemaMigrate": bool(manifest.enterprise_adapter_name),
                "wave2CatalogSyncMode": wave2_mode,
                "migrationRevisionTrigger": "spec.core.generation hashes into enterprise-rds-ca and hook Job fabrik.example.org/migration-revision (sha256:<hex>) and stamps fabrik.example.org/cell-generation",
            },
            "reconcileTargets": ["Application/host", "Application/kernel", "Application/installation", f"{manifest.controller_namespace}/workspace-controller"],
        },
    ]

    return {
        "mode": "dry-run",
        "phase": phase,
        "installation": manifest.name,
        "typ": manifest.typ,
        "datenklasse": manifest.datenklasse,
        "lebensdauer": manifest.lebensdauer,
        "allowCellReset": manifest.allow_cell_reset,
        "currentGeneration": manifest.current_generation,
        "nextGeneration": next_generation,
        "pinGateReady": pin_ready,
        "clusterAttestation": attestation,
        "steps": steps,
    }


def _patch_argo_app_sync(kubectl: KubectlRunner, app_name: str, automated: dict[str, Any] | None) -> bool:
    payload = json.dumps({"spec": {"syncPolicy": {"automated": automated}}})
    proc = kubectl.run(["-n", "argocd", "patch", "application.argoproj.io", app_name, "--type=merge", "-p", payload], check=False)
    if proc.returncode != 0:
        if "NotFound" in (proc.stderr + proc.stdout):
            return False
        raise ResetExecutionError(f"failed to patch Application/argocd/{app_name}: {proc.stderr.strip()}")
    return True


def _patch_argo_appset_sync(kubectl: KubectlRunner, appset_name: str, automated: dict[str, Any] | None) -> bool:
    payload = json.dumps({"spec": {"template": {"spec": {"syncPolicy": {"automated": automated}}}}})
    proc = kubectl.run(
        ["-n", "argocd", "patch", "applicationset.argoproj.io", appset_name, "--type=merge", "-p", payload],
        check=False,
    )
    if proc.returncode != 0:
        if "NotFound" in (proc.stderr + proc.stdout):
            return False
        raise ResetExecutionError(f"failed to patch ApplicationSet/argocd/{appset_name}: {proc.stderr.strip()}")
    return True


def quiesce_kernel_scopes_via_api(
    *,
    kernel_api_url: str,
    factory: str,
    ca_file: pathlib.Path,
    bearer_token: str | None = None,
    opener: urllib.request.OpenerDirector | None = None,
) -> dict[str, Any]:
    """Optional Step 2a: invoke operator API `POST /v1/stop` (bereich.gestoppt) over verified HTTPS (no redirects)."""
    base = _validate_https_url(kernel_api_url, allowed_hosts=ALLOWED_KERNEL_API_HOSTS, label="--kernel-api-url")
    if not ca_file.is_file():
        raise ResetGuardError(f"kernel API CA file not found: {ca_file}")
    ctx = ssl.create_default_context(cafile=str(ca_file))
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    http_opener = (
        opener
        if opener is not None
        else urllib.request.build_opener(_NoRedirectHandler(), urllib.request.HTTPSHandler(context=ctx))
    )
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if bearer_token:
        headers["Authorization"] = f"Bearer {bearer_token}"
    req = urllib.request.Request(
        f"{base}/v1/stop",
        data=json.dumps({"object_type": factory}).encode("utf-8"),
        method="POST",
        headers=headers,
    )
    try:
        with http_opener.open(req, timeout=30) as resp:
            status = int(getattr(resp, "status", 200))
            _ = resp.read(4096)
    except urllib.error.HTTPError as exc:
        raise ResetExecutionError(f"kernel scope quiesce POST /v1/stop failed with HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ResetExecutionError(f"kernel scope quiesce POST /v1/stop failed: {type(exc).__name__}") from exc
    if status < 200 or status >= 300:
        raise ResetExecutionError(f"kernel scope quiesce POST /v1/stop returned unexpected HTTP {status}")
    return {"invoked": True, "event": "bereich.gestoppt", "objectType": factory, "httpStatus": status}


def _deployment_wait_selector(dep_item: dict[str, Any], fallback: str) -> str:
    match_labels = ((dep_item.get("spec") or {}).get("selector") or {}).get("matchLabels")
    if isinstance(match_labels, dict) and match_labels:
        sel_str = ",".join(
            f"{k}={v}" for k, v in sorted(match_labels.items()) if isinstance(k, str) and isinstance(v, str)
        )
        if sel_str:
            return sel_str
    return fallback


def execute_quiesce_step(
    kubectl: KubectlRunner,
    manifest: ManifestSummary,
    *,
    kernel_api_url: str | None = None,
    kernel_ca_file: pathlib.Path | None = None,
    kernel_operator_token: str | None = None,
) -> dict[str, Any]:
    """Step 2: optionally emit bereich.gestoppt via operator API, pause Argo CD sync, scale down writers & Streams, and wait for pods to stop."""
    scope_quiesce: dict[str, Any] = {"invoked": False, "mode": "scale-down-only", "event": "bereich.gestoppt"}
    if kernel_api_url:
        if kernel_ca_file is None:
            raise ResetGuardError("--kernel-api-url requires --kernel-ca <pem-path> for verified TLS")
        scope_quiesce = quiesce_kernel_scopes_via_api(
            kernel_api_url=kernel_api_url,
            factory=manifest.factory,
            ca_file=kernel_ca_file,
            bearer_token=kernel_operator_token,
        )

    # Pause parent Applications (host, installation) strictly BEFORE child Applications so parent selfHeal cannot revert child pauses.
    # Inspect each candidate Application before patching so missing apps are not falsely reported and ApplicationSet-owned children are noted.
    child_apps = sorted(
        ["kernel"]
        + [f"adapter-{a}" for a in manifest.declared_adapters]
        + [f"scheduler-{s}" for s in manifest.active_schedulers]
        + [f"stream-{s}" for s in manifest.declared_streams]
    )
    candidate_apps = ["host", "installation"] + child_apps
    paused_apps: list[str] = []
    paused_appsets: list[str] = []
    seen_appsets: set[str] = set()
    app_set_managed: list[str] = []
    for app in candidate_apps:
        app_obj = kubectl.get_json(["-n", "argocd", "get", "application.argoproj.io", app], allow_not_found=True)
        if app_obj is None:
            continue
        owners = (app_obj.get("metadata") or {}).get("ownerReferences") or []
        for o in owners:
            if isinstance(o, dict) and o.get("kind") == "ApplicationSet":
                if app not in app_set_managed:
                    app_set_managed.append(app)
                as_name = o.get("name")
                if isinstance(as_name, str) and as_name and as_name not in seen_appsets:
                    seen_appsets.add(as_name)
                    if _patch_argo_appset_sync(kubectl, as_name, None):
                        paused_appsets.append(as_name)
        if _patch_argo_app_sync(kubectl, app, None):
            paused_apps.append(app)

    scaled: list[str] = []
    wait_selectors: list[tuple[str, str]] = []
    for sel in ("app.kubernetes.io/name=nexus-kernel", "app.kubernetes.io/name=pgbouncer-journal"):
        core_deps = kubectl.get_json(["-n", "core", "get", "deployments.apps", "-l", sel], allow_not_found=True)
        for item in (core_deps or {}).get("items") or []:
            if not isinstance(item, dict):
                continue
            dname = (item.get("metadata") or {}).get("name")
            if isinstance(dname, str) and dname:
                kubectl.run(["-n", "core", "scale", "deployment.apps", dname, "--replicas=0"])
                scaled.append(f"core/{dname}")
                wait_selectors.append(("core", _deployment_wait_selector(item, sel)))

    extra_namespaces = (
        [f"adapter-{a}" for a in manifest.declared_adapters]
        + [f"scheduler-{s}" for s in manifest.active_schedulers]
        + [f"stream-{s}" for s in manifest.declared_streams]
    )
    for ns in extra_namespaces:
        deps = kubectl.get_json(["-n", ns, "get", "deployments.apps"], allow_not_found=True)
        for item in (deps or {}).get("items") or []:
            if not isinstance(item, dict):
                continue
            dname = (item.get("metadata") or {}).get("name")
            if isinstance(dname, str) and dname:
                kubectl.run(["-n", ns, "scale", "deployment.apps", dname, "--replicas=0"])
                scaled.append(f"{ns}/{dname}")
                wait_selectors.append((ns, _deployment_wait_selector(item, f"app.kubernetes.io/name={dname}")))

    seen_ctrl: set[str] = set()
    for ctrl_sel in ("app.kubernetes.io/name=workspace-controller", "app.kubernetes.io/component=workspace-controller"):
        ctrl_deps = kubectl.get_json(
            ["-n", manifest.controller_namespace, "get", "deployments.apps", "-l", ctrl_sel],
            allow_not_found=True,
        )
        for item in (ctrl_deps or {}).get("items") or []:
            if not isinstance(item, dict):
                continue
            dname = (item.get("metadata") or {}).get("name")
            if isinstance(dname, str) and dname and dname not in seen_ctrl:
                seen_ctrl.add(dname)
                kubectl.run(["-n", manifest.controller_namespace, "scale", "deployment.apps", dname, "--replicas=0"])
                scaled.append(f"{manifest.controller_namespace}/{dname}")
                wait_selectors.append(
                    (manifest.controller_namespace, _deployment_wait_selector(item, ctrl_sel))
                )

    seen_waits: set[tuple[str, str]] = set()
    for ns, selector in wait_selectors:
        if (ns, selector) in seen_waits:
            continue
        seen_waits.add((ns, selector))
        proc = kubectl.run(
            [
                "-n",
                ns,
                "wait",
                "--for=delete",
                "pod",
                "-l",
                selector,
                "--field-selector=status.phase!=Succeeded,status.phase!=Failed",
                "--timeout=180s",
            ],
            check=False,
        )
        if proc.returncode != 0 and "no matching resources found" not in (proc.stderr + proc.stdout).lower():
            raise ResetExecutionError(f"timed out waiting for pods ({ns} -l {selector}) to terminate: {proc.stderr.strip()}")

    return {
        "scopeQuiesce": scope_quiesce,
        "pausedApplications": paused_apps,
        "pausedApplicationSets": paused_appsets,
        "applicationSetManagedApps": app_set_managed,
        "scaledToZero": scaled,
    }


def execute_keycloak_prune(
    kc: KeycloakAdminClient,
    manifest: ManifestSummary,
    *,
    synthetic_prefixes: tuple[str, ...] = DEFAULT_SYNTHETIC_USER_PREFIXES,
    preserve_users: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Step 3: attest target realm, revoke all active realm sessions, and prune non-permanent synthetic users & non-platform subgroups."""
    kc.verify_realm_exists()
    kc.logout_all_sessions()

    users = kc.list_all_users()
    user_groups: dict[str, list[str]] = {}
    for u in users:
        uid = str(u.get("id") or "")
        if uid:
            user_groups[uid] = kc.list_user_groups(uid)
    user_plan = classify_keycloak_users(
        users,
        user_groups,
        factory=manifest.factory,
        probe_user=manifest.probe_user,
        synthetic_prefixes=synthetic_prefixes,
        preserve_users=preserve_users,
    )
    deleted_users: list[str] = []
    for item in user_plan["prune"]:
        kc.delete_user(item["id"])
        deleted_users.append(item["username"])

    group_tree = kc.list_group_tree()
    group_plan = classify_keycloak_groups(group_tree, factory=manifest.factory)
    deleted_groups: list[str] = []
    for item in group_plan["prune"]:
        kc.delete_group(item["id"])
        deleted_groups.append(item["path"])

    return {
        "sessionsRevoked": True,
        "deletedUsers": deleted_users,
        "preservedUserCount": len(user_plan["preserve"]),
        "unclassifiedPreservedUsers": [u["username"] for u in user_plan["unclassified_preserved"]],
        "deletedGroups": deleted_groups,
        "preservedGroups": [g["path"] for g in group_plan["preserve"]],
    }


def _wait_for_job_complete(
    kubectl: KubectlRunner,
    namespace: str,
    job_name: str,
    *,
    expected_revision: str | None = None,
    expected_generation: str | None = None,
    timeout_s: float = 600.0,
    poll_interval_s: float = 3.0,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Poll a Kubernetes Job until Complete; fail fast on Failed with non-secret pod logs collected before cleanup."""
    deadline = clock_fn() + timeout_s
    while True:
        job = kubectl.get_json(["-n", namespace, "get", "job.batch", job_name], allow_not_found=True)
        if isinstance(job, dict):
            annotations = (job.get("metadata") or {}).get("annotations") or {}
            rev_ok = expected_revision is None or annotations.get("fabrik.example.org/migration-revision") == expected_revision
            gen_ok = expected_generation is None or annotations.get("fabrik.example.org/cell-generation") == expected_generation
            if rev_ok and gen_ok:
                conditions = (job.get("status") or {}).get("conditions") or []
                for cond in conditions:
                    if not isinstance(cond, dict):
                        continue
                    ctype = cond.get("type")
                    cstatus = cond.get("status")
                    if ctype == "Complete" and cstatus == "True":
                        return {
                            "job": f"{namespace}/{job_name}",
                            "status": "Complete",
                            "migrationRevision": annotations.get("fabrik.example.org/migration-revision"),
                            "cellGeneration": annotations.get("fabrik.example.org/cell-generation"),
                        }
                    if ctype == "Failed" and cstatus == "True":
                        log_proc = kubectl.run(["-n", namespace, "logs", f"job/{job_name}", "--tail=80"], check=False)
                        tail = (log_proc.stdout or log_proc.stderr or "").strip()
                        reason = cond.get("reason") or "JobFailed"
                        msg = cond.get("message") or ""
                        raise ResetExecutionError(
                            f"Job {namespace}/{job_name} failed ({reason}: {msg}). Last logs:\n{tail or '<no logs>'}"
                        )
        if clock_fn() >= deadline:
            raise ResetExecutionError(
                f"timed out after {int(timeout_s)}s waiting for Job {namespace}/{job_name} "
                f"(expected_generation={expected_generation!r}, expected_revision={expected_revision!r}) to complete"
            )
        sleep_fn(poll_interval_s)


def _cleanup_zentrale_objects(
    kubectl: KubectlRunner,
    objects: list[dict[str, Any]],
    es_names: list[str],
) -> list[str]:
    """Delete all ephemeral namespace-zentrale objects AND target Secrets and verify each is absent."""
    cleanup_errors: list[str] = []
    for obj in reversed(objects):
        kind = obj["kind"]
        name = obj["metadata"]["name"]
        proc = kubectl.run(["-n", "zentrale", "delete", kind, name, "--ignore-not-found", "--wait=true"], check=False)
        if proc.returncode != 0:
            cleanup_errors.append(f"delete {kind}/{name}: {proc.stderr.strip()}")

    # Explicitly delete ESO target Secrets as defense-in-depth in case ESO deletion lags.
    for sec_name in es_names:
        proc = kubectl.run(["-n", "zentrale", "delete", "secret", sec_name, "--ignore-not-found", "--wait=true"], check=False)
        if proc.returncode != 0:
            cleanup_errors.append(f"delete Secret/{sec_name}: {proc.stderr.strip()}")

    # Verify every created object and every target Secret is actually gone.
    for obj in objects:
        kind = obj["kind"]
        name = obj["metadata"]["name"]
        try:
            still_there = kubectl.get_json(["-n", "zentrale", "get", kind, name], allow_not_found=True)
        except ResetExecutionError as exc:
            cleanup_errors.append(f"verify {kind}/{name}: {exc}")
            continue
        if still_there is not None:
            cleanup_errors.append(f"leftover {kind}/zentrale/{name} still exists after delete")

    for sec_name in es_names:
        try:
            still_there = kubectl.get_json(["-n", "zentrale", "get", "secret", sec_name], allow_not_found=True)
        except ResetExecutionError as exc:
            cleanup_errors.append(f"verify Secret/{sec_name}: {exc}")
            continue
        if still_there is not None:
            cleanup_errors.append(f"leftover Secret/zentrale/{sec_name} still exists after delete")

    return cleanup_errors


def execute_zentrale_db_recreate(
    kubectl: KubectlRunner,
    manifest: ManifestSummary,
    *,
    next_generation: str,
    rds_host: str,
    master_secret_arn: str,
    mode: str = "drop",
    poll_interval_s: float = 3.0,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Step 4a (`mode='drop'`) or Step 4b (`mode='bootstrap'`): run ephemeral namespace-zentrale Job with verified cleanup."""
    objects = build_zentrale_db_reset_manifests(
        manifest,
        next_generation=next_generation,
        rds_host=rds_host,
        master_secret_arn=master_secret_arn,
        mode=mode,
    )
    job_name = f"nonprod-{mode}-{next_generation}"
    docs_yaml = "---\n".join(yaml.safe_dump(obj, sort_keys=False) for obj in objects)
    es_names = [obj["metadata"]["name"] for obj in objects if obj["kind"] == "ExternalSecret"]

    # Convert SIGTERM to KeyboardInterrupt during the live Job window so `finally` always cleans up secrets in zentrale.
    prev_sigterm = None
    sigterm_installed = False
    try:
        prev_sigterm = signal.getsignal(signal.SIGTERM)

        def _on_sigterm(_signum: int, _frame: Any) -> None:
            raise KeyboardInterrupt("received SIGTERM during ephemeral zentrale DB Job")

        signal.signal(signal.SIGTERM, _on_sigterm)
        sigterm_installed = True
    except (ValueError, OSError):
        sigterm_installed = False

    primary_exc: BaseException | None = None
    cleanup_errors: list[str] = []
    try:
        # Remove any stale Job/objects with the same prefix from an interrupted retry before applying immutable ConfigMap.
        pre_clean = _cleanup_zentrale_objects(kubectl, objects, es_names)
        if pre_clean:
            raise ResetExecutionError("pre-apply cleanup of stale zentrale objects failed: " + "; ".join(pre_clean))
        kubectl.run(["-n", "zentrale", "apply", "-f", "-"], stdin_text=docs_yaml)
        for es_name in es_names:
            kubectl.run(
                [
                    "-n",
                    "zentrale",
                    "wait",
                    "--for=condition=Ready",
                    f"externalsecret.external-secrets.io/{es_name}",
                    "--timeout=120s",
                ]
            )
        _wait_for_job_complete(
            kubectl,
            "zentrale",
            job_name,
            timeout_s=600.0,
            poll_interval_s=poll_interval_s,
            sleep_fn=sleep_fn,
            clock_fn=clock_fn,
        )
    except BaseException as exc:
        primary_exc = exc
        raise
    finally:
        cleanup_errors = _cleanup_zentrale_objects(kubectl, objects, es_names)
        if sigterm_installed and prev_sigterm is not None:
            try:
                signal.signal(signal.SIGTERM, prev_sigterm)
            except (ValueError, OSError):
                pass
        if cleanup_errors and primary_exc is None:
            raise ResetExecutionError(
                "ephemeral namespace-zentrale cleanup verification failed; remove leftover objects manually: "
                + "; ".join(cleanup_errors)
            )
        if cleanup_errors and isinstance(primary_exc, ResetExecutionError):
            primary_exc.args = (
                f"{primary_exc}; ALSO cleanup verification failed: {'; '.join(cleanup_errors)}",
            )

    return {
        "mode": mode,
        "job": f"zentrale/{job_name}",
        "targetDatabases": ["kern"] + (["enterprise"] if manifest.enterprise_adapter_name else []),
        "cleanedUp": True,
        "cleanupErrors": cleanup_errors,
    }


def _wait_for_kernel_app_next_generation(
    kubectl: KubectlRunner,
    *,
    next_generation: str,
    timeout_s: float = 300.0,
    poll_interval_s: float = 3.0,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Wait until Application/argocd/kernel carries next_generation and verify zero running kernel node pods before bootstrap.

    Note: nexus-kernel's migrate Job is a Helm pre-install/pre-upgrade (Argo CD PreSync) hook that needs `kern` to
    exist before Argo CD syncs `core/*-input`. Therefore bootstrap MUST run after `Application/kernel` carries
    `next_generation` (with zero running kernel pods), and `core/*-input` convergence is verified AFTER bootstrap.
    """
    deadline = clock_fn() + timeout_s
    last_app_gen: str | None = None
    while True:
        kernel_app = kubectl.get_json(["-n", "argocd", "get", "application.argoproj.io", "kernel"], allow_not_found=True)
        last_app_gen = _extract_kernel_app_generation(kernel_app)
        if last_app_gen == next_generation:
            pods = kubectl.get_json(
                ["-n", "core", "get", "pods", "-l", "app.kubernetes.io/name=nexus-kernel,app.kubernetes.io/component=node"],
                allow_not_found=True,
            )
            running_pods: list[str] = []
            for p in (pods or {}).get("items") or []:
                if not isinstance(p, dict):
                    continue
                phase = (p.get("status") or {}).get("phase")
                if phase in ("Running", "Pending"):
                    pname = (p.get("metadata") or {}).get("name") or "<unknown>"
                    running_pods.append(f"{pname}({phase})")
            if running_pods:
                raise ResetExecutionError(
                    "refused to bootstrap kern while nexus-kernel node pods are still active before DB bootstrap: "
                    + ", ".join(running_pods)
                )
            return {"kernelAppGeneration": last_app_gen, "activeKernelPodsBeforeBootstrap": 0}
        if clock_fn() >= deadline:
            raise ResetExecutionError(
                f"timed out after {int(timeout_s)}s waiting for Application/argocd/kernel "
                f"to attest generation {next_generation!r} (got kernelApp={last_app_gen!r})"
            )
        sleep_fn(poll_interval_s)


def _wait_for_kernel_input_next_generation(
    kubectl: KubectlRunner,
    *,
    next_generation: str,
    timeout_s: float = 300.0,
    poll_interval_s: float = 3.0,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
) -> str:
    """Wait post-bootstrap until core/*-input ConfigMap (single input.json or N56c chunked manifest.json) attests next_generation."""
    deadline = clock_fn() + timeout_s
    last_in_gen: str | None = None
    while True:
        input_cm, input_parts = _find_kernel_input_configmaps(kubectl)
        last_in_gen = _extract_kernel_input_generation(input_cm, input_parts)
        if last_in_gen == next_generation:
            return last_in_gen
        if clock_fn() >= deadline:
            raise ResetExecutionError(
                f"timed out after {int(timeout_s)}s waiting for post-bootstrap core/*-input "
                f"to attest generation {next_generation!r} (got kernelInput={last_in_gen!r})"
            )
        sleep_fn(poll_interval_s)


def _wait_for_deployment_ready(
    kubectl: KubectlRunner,
    namespace: str,
    label_selector: str | tuple[str, ...],
    *,
    timeout_s: float = 600.0,
    poll_interval_s: float = 3.0,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
) -> list[str]:
    """Wait until >= 1 matching Deployment exists with spec.replicas >= 1 and full readyReplicas convergence."""
    selectors = (label_selector,) if isinstance(label_selector, str) else label_selector
    deadline = clock_fn() + timeout_s
    while True:
        items: list[dict[str, Any]] = []
        for sel in selectors:
            deps = kubectl.get_json(["-n", namespace, "get", "deployments.apps", "-l", sel], allow_not_found=True)
            found = [d for d in ((deps or {}).get("items") or []) if isinstance(d, dict)]
            if found:
                items = found
                break
        if items:
            ready_names: list[str] = []
            all_ready = True
            for item in items:
                meta = item.get("metadata") or {}
                spec = item.get("spec") or {}
                status = item.get("status") or {}
                dname = str(meta.get("name") or "")
                gen = int(meta.get("generation") or 0)
                obs_gen = int(status.get("observedGeneration") or 0)
                desired = int(spec.get("replicas") if spec.get("replicas") is not None else 1)
                updated = int(status.get("updatedReplicas") or 0)
                available = int(status.get("availableReplicas") or 0)
                ready = int(status.get("readyReplicas") or 0)
                if desired < 1 or obs_gen < gen or updated < desired or available < desired or ready < desired:
                    all_ready = False
                    break
                ready_names.append(f"{namespace}/{dname}")
            if all_ready and ready_names:
                return ready_names
        if clock_fn() >= deadline:
            raise ResetExecutionError(
                f"timed out after {int(timeout_s)}s waiting for Deployments ({namespace} -l {' | '.join(selectors)}) "
                "to scale >= 1 replica and report full readyReplicas"
            )
        sleep_fn(poll_interval_s)


def _wait_for_enterprise_migration_revision(
    kubectl: KubectlRunner,
    adapter_ns: str,
    *,
    next_generation: str,
    timeout_s: float = 300.0,
    poll_interval_s: float = 3.0,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
) -> str:
    """Wait until ConfigMap/enterprise-rds-ca carries fabrik.example.org/cell-generation == next_generation and sha256 migration-revision."""
    deadline = clock_fn() + timeout_s
    last_gen: str | None = None
    last_rev: str | None = None
    while True:
        cm = kubectl.get_json(["-n", adapter_ns, "get", "configmap", "enterprise-rds-ca"], allow_not_found=True)
        if isinstance(cm, dict):
            ann = (cm.get("metadata") or {}).get("annotations") or {}
            cell_gen = ann.get("fabrik.example.org/cell-generation")
            rev = ann.get("fabrik.example.org/migration-revision")
            if isinstance(cell_gen, str):
                last_gen = cell_gen
            if isinstance(rev, str):
                last_rev = rev
            if cell_gen == next_generation and isinstance(rev, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", rev):
                return rev
        if clock_fn() >= deadline:
            raise ResetExecutionError(
                f"timed out waiting for ConfigMap/{adapter_ns}/enterprise-rds-ca to stamp "
                f"fabrik.example.org/cell-generation={next_generation!r} with a sha256 migration-revision "
                f"(last observed: cellGeneration={last_gen!r}, migrationRevision={last_rev!r})"
            )
        sleep_fn(poll_interval_s)


def _clear_failed_hook_jobs(kubectl: KubectlRunner, namespace: str, label_selector: str) -> None:
    """Remove PreSync/Sync hook Jobs that failed while databases were still dropped before Step 4b bootstrap."""
    jobs = kubectl.get_json(["-n", namespace, "get", "jobs.batch", "-l", label_selector], allow_not_found=True)
    for item in (jobs or {}).get("items") or []:
        if not isinstance(item, dict):
            continue
        conds = (item.get("status") or {}).get("conditions") or []
        if any(isinstance(c, dict) and c.get("type") == "Failed" and c.get("status") == "True" for c in conds):
            jname = (item.get("metadata") or {}).get("name")
            if isinstance(jname, str) and jname:
                kubectl.run(["-n", namespace, "delete", "job.batch", jname, "--ignore-not-found", "--wait=true"], check=False)


def execute_reconcile_step(
    kubectl: KubectlRunner,
    manifest: ManifestSummary,
    *,
    next_generation: str,
    rds_host: str,
    master_secret_arn: str,
    poll_interval_s: float = 3.0,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Step 5 + Step 4b: deadlock-free, race-free reconcile.

    1. Resume ONLY Application/argocd/host (never directly patching Application/kernel or child apps).
    2. Wait until Application/argocd/kernel carries next_generation AND zero nexus-kernel node pods are running
       (while kern stays dropped so zero old-generation pods can write an empty DB, and without waiting on core/*-input
       before bootstrap since nexus-kernel's PreSync migrate hook requires kern to exist first).
    3. Run Step 4b ephemeral namespace-zentrale bootstrap Job (bootstrap-kern.sql + bootstrap-enterprise.sql).
    4. Clear any pre-bootstrap failed PreSync migrate Job in core, hard-refresh kernel & host, and verify post-bootstrap
       core/*-input ConfigMap (input.json or chunked manifest.json) attests next_generation.
    5. Resume Application/argocd/installation declaratively (zero hardcoded child syncPolicy or replica overrides).
    6. Verify real Deployment readiness (spec.replicas >= 1, readyReplicas >= spec.replicas) and generation-stamped
       (fabrik.example.org/cell-generation + sha256 migration-revision) Wave-1 schema-migrate & Wave-2 catalog-sync Jobs.
    """
    # 5a. Resume ONLY Application/argocd/host and wait for Application/kernel next_generation with 0 running node pods.
    _patch_argo_app_sync(kubectl, "host", {"prune": True, "selfHeal": True})
    kubectl.run(
        ["-n", "argocd", "annotate", "application.argoproj.io", "host", "argocd.argoproj.io/refresh=hard", "--overwrite"],
        check=False,
    )
    kernel_app_attested = _wait_for_kernel_app_next_generation(
        kubectl,
        next_generation=next_generation,
        poll_interval_s=poll_interval_s,
        sleep_fn=sleep_fn,
        clock_fn=clock_fn,
    )

    # 4b. Bootstrap kern (+ enterprise) ONLY AFTER Application/kernel attests next_generation with 0 running pods.
    bootstrap_result = execute_zentrale_db_recreate(
        kubectl,
        manifest,
        next_generation=next_generation,
        rds_host=rds_host,
        master_secret_arn=master_secret_arn,
        mode="bootstrap",
        poll_interval_s=poll_interval_s,
        sleep_fn=sleep_fn,
        clock_fn=clock_fn,
    )

    # Clear any PreSync migrate Job that failed while kern was dropped during Step 5a, then refresh kernel & host.
    _clear_failed_hook_jobs(kubectl, "core", "app.kubernetes.io/name=nexus-kernel")
    for app in ("host", "kernel"):
        kubectl.run(
            ["-n", "argocd", "annotate", "application.argoproj.io", app, "argocd.argoproj.io/refresh=hard", "--overwrite"],
            check=False,
        )

    # 5b. Verify post-bootstrap core/*-input ConfigMap attests next_generation, then resume Application/installation.
    post_bootstrap_input_gen = _wait_for_kernel_input_next_generation(
        kubectl,
        next_generation=next_generation,
        poll_interval_s=poll_interval_s,
        sleep_fn=sleep_fn,
        clock_fn=clock_fn,
    )
    _patch_argo_app_sync(kubectl, "installation", {"prune": True, "selfHeal": True})
    kubectl.run(
        ["-n", "argocd", "annotate", "application.argoproj.io", "installation", "argocd.argoproj.io/refresh=hard", "--overwrite"],
        check=False,
    )

    # 5c. Verify real Deployment readiness (never accepting 0-replica Deployments) and generation-stamped hook Jobs.
    ready_controller = _wait_for_deployment_ready(
        kubectl,
        manifest.controller_namespace,
        ("app.kubernetes.io/name=workspace-controller", "app.kubernetes.io/component=workspace-controller"),
        timeout_s=300.0,
        poll_interval_s=poll_interval_s,
        sleep_fn=sleep_fn,
        clock_fn=clock_fn,
    )
    ready_kernel = _wait_for_deployment_ready(
        kubectl,
        "core",
        "app.kubernetes.io/name=nexus-kernel",
        timeout_s=600.0,
        poll_interval_s=poll_interval_s,
        sleep_fn=sleep_fn,
        clock_fn=clock_fn,
    )

    enterprise_result: dict[str, Any] = {"enabled": False}
    if manifest.enterprise_adapter_name and manifest.enterprise_rds_ready:
        ent_ns = f"adapter-{manifest.enterprise_adapter_name}"
        expected_rev = _wait_for_enterprise_migration_revision(
            kubectl,
            ent_ns,
            next_generation=next_generation,
            poll_interval_s=poll_interval_s,
            sleep_fn=sleep_fn,
            clock_fn=clock_fn,
        )
        mig_job_name = f"{manifest.enterprise_adapter_name}-schema-migrate"
        existing_mig = kubectl.get_json(["-n", ent_ns, "get", "job.batch", mig_job_name], allow_not_found=True)
        if isinstance(existing_mig, dict):
            conds = (existing_mig.get("status") or {}).get("conditions") or []
            if any(isinstance(c, dict) and c.get("type") == "Failed" and c.get("status") == "True" for c in conds):
                kubectl.run(["-n", ent_ns, "delete", "job.batch", mig_job_name, "--ignore-not-found", "--wait=true"], check=False)
                kubectl.run(
                    ["-n", "argocd", "annotate", "application.argoproj.io", "host", "argocd.argoproj.io/refresh=hard", "--overwrite"],
                    check=False,
                )

        mig_res = _wait_for_job_complete(
            kubectl,
            ent_ns,
            mig_job_name,
            expected_revision=expected_rev,
            expected_generation=next_generation,
            timeout_s=300.0,
            poll_interval_s=poll_interval_s,
            sleep_fn=sleep_fn,
            clock_fn=clock_fn,
        )
        cat_res = None
        if manifest.enterprise_catalog_cm:
            cat_res = _wait_for_job_complete(
                kubectl,
                ent_ns,
                f"{manifest.enterprise_adapter_name}-catalog-sync",
                expected_revision=expected_rev,
                expected_generation=next_generation,
                timeout_s=300.0,
                poll_interval_s=poll_interval_s,
                sleep_fn=sleep_fn,
                clock_fn=clock_fn,
            )
        ready_adapter = _wait_for_deployment_ready(
            kubectl,
            ent_ns,
            ("app.kubernetes.io/name=binding-adapter", "app.kubernetes.io/component=binding-adapter"),
            timeout_s=300.0,
            poll_interval_s=poll_interval_s,
            sleep_fn=sleep_fn,
            clock_fn=clock_fn,
        )
        enterprise_result = {
            "enabled": True,
            "cellGeneration": next_generation,
            "migrationRevision": expected_rev,
            "schemaMigrate": mig_res,
            "catalogSync": cat_res,
            "readyDeployments": ready_adapter,
        }

    return {
        "generation": next_generation,
        "resumedTopLevelApplications": ["host", "installation"],
        "kernelAppAttestedBeforeBootstrap": kernel_app_attested,
        "step4b_bootstrap": bootstrap_result,
        "kernelInputAttestedAfterBootstrap": post_bootstrap_input_gen,
        "readyControllerDeployments": ready_controller,
        "readyKernelDeployments": ready_kernel,
        "enterpriseAdapter": enterprise_result,
    }


def _read_keycloak_bootstrap_creds(kubectl: KubectlRunner) -> tuple[str, str]:
    """Read Keycloak bootstrap admin credentials strictly from the attested cluster (no ambient env overrides)."""
    sec = kubectl.get_json(["-n", "zentrale", "get", "secret", "keycloak-bootstrap"])
    data = (sec or {}).get("data") if isinstance(sec, dict) else None
    if not isinstance(data, dict) or not data.get("username") or not data.get("password"):
        raise ResetExecutionError("Secret/zentrale/keycloak-bootstrap lacks username/password")
    try:
        user = base64.b64decode(data["username"]).decode("utf-8").strip()
        passwd = base64.b64decode(data["password"]).decode("utf-8").strip()
    except (ValueError, UnicodeDecodeError) as exc:
        raise ResetExecutionError(f"Secret/zentrale/keycloak-bootstrap contains invalid base64/UTF-8: {exc}") from exc
    if not user or not passwd:
        raise ResetExecutionError("Secret/zentrale/keycloak-bootstrap contains empty username or password")
    return user, passwd


def _extract_keycloak_ca(kubectl: KubectlRunner, target_path: pathlib.Path) -> pathlib.Path:
    """Harvest Keycloak's public CA certificate strictly from the attested cluster into target_path."""
    cm = kubectl.get_json(["-n", "core", "get", "configmap", "kern-identity-roots"], allow_not_found=True)
    ca_pem = None
    if isinstance(cm, dict) and isinstance(cm.get("data"), dict):
        for val in cm["data"].values():
            if isinstance(val, str) and "BEGIN CERTIFICATE" in val:
                ca_pem = val
                break
    if not ca_pem:
        sec = kubectl.get_json(["-n", "zentrale", "get", "secret", "keycloak-tls"], allow_not_found=True)
        b64 = ((sec or {}).get("data") or {}).get("ca.crt") if isinstance(sec, dict) else None
        if isinstance(b64, str) and b64:
            try:
                ca_pem = base64.b64decode(b64).decode("utf-8")
            except (ValueError, UnicodeDecodeError) as exc:
                raise ResetExecutionError(f"Secret/zentrale/keycloak-tls ca.crt invalid: {exc}") from exc
    if not ca_pem or not CERT_PEM_RE.fullmatch(ca_pem):
        raise ResetExecutionError("could not harvest valid PEM CA certificate for Keycloak TLS verification")
    target_path.write_text(ca_pem, encoding="utf-8")
    return target_path


def _aws_cli_env_without_loopback_proxy() -> dict[str, str]:
    """Strip loopback-only HTTP(S) proxy env vars (e.g. keycloak_proxy.py) when calling AWS APIs."""
    env = dict(os.environ)
    for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        raw = env.get(key)
        if not raw:
            continue
        parsed = urllib.parse.urlparse(raw if "://" in raw else f"http://{raw}")
        host = (parsed.hostname or "").lower()
        if host in ("127.0.0.1", "localhost", "::1"):
            env.pop(key, None)
    return env


def _resolve_rds_metadata(
    manifest: ManifestSummary,
    *,
    rds_host: str | None,
    master_secret_arn: str | None,
    exec_fn: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> tuple[str, str]:
    """Resolve metadata-only RDS host and master_secret_arn (never reading any secret value)."""
    if rds_host and master_secret_arn:
        return rds_host, master_secret_arn
    db_id = manifest.rds_instance_id
    try:
        proc = exec_fn(
            [
                "aws",
                "rds",
                "describe-db-instances",
                "--region",
                manifest.region,
                "--db-instance-identifier",
                db_id,
                "--output",
                "json",
            ],
            capture_output=True,
            text=True,
            check=False,
            env=_aws_cli_env_without_loopback_proxy(),
        )
    except OSError as exc:
        raise ResetExecutionError(f"failed to invoke aws CLI to resolve RDS metadata: {exc}") from exc
    if proc.returncode != 0:
        raise ResetExecutionError(
            f"aws rds describe-db-instances failed for {db_id} (or pass --rds-host and --master-secret-arn): {proc.stderr.strip()}"
        )
    try:
        doc = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise ResetExecutionError(f"aws rds describe-db-instances returned invalid JSON: {exc}") from exc
    inst = (doc.get("DBInstances") or [{}])[0] if isinstance(doc, dict) else {}
    resolved_host = rds_host or ((inst.get("Endpoint") or {}).get("Address") or "")
    resolved_arn = master_secret_arn or ((inst.get("MasterUserSecret") or {}).get("SecretArn") or "")
    return str(resolved_host), str(resolved_arn)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Domain-neutral, triple-gated Non-Prod (bau/exp) Full-Cell Generation & Reset CLI (dry-run default).",
    )
    parser.add_argument("--manifest", required=True, type=pathlib.Path, help="Path to infra/installationen/<installation>.yaml")
    parser.add_argument("--next-generation", required=True, help="Strictly monotonic (+1) target generation ^gen-[0-9]{4}$ (e.g. gen-0002)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", default=False, help="Plan and validate only (default)")
    mode.add_argument("--execute", action="store_true", default=False, help="Execute non-prod full-cell reset (requires --confirm-installation and --kube-context)")
    parser.add_argument(
        "--phase",
        choices=("all", "prepare", "reconcile"),
        default="all",
        help=(
            "Execution phase: 'prepare' runs Steps 1-4a (quiesce, Keycloak prune, drop kern/enterprise WITH FORCE); "
            "'reconcile' runs Steps 5a -> 4b -> 5b (resume host, verify kernel next_generation, bootstrap DBs, resume "
            "installation & verify Wave-1/Wave-2); 'all' plans all 5 steps in dry-run (default)."
        ),
    )
    parser.add_argument("--confirm-installation", help="Required with --execute: must equal metadata.name and live cluster installation name")
    parser.add_argument("--kube-context", help="Explicit kubectl context name (required with --execute)")
    parser.add_argument("--kubeconfig", help="Optional explicit kubeconfig path")
    parser.add_argument("--attestation-json", type=pathlib.Path, help="Offline attestation JSON file (allowed in --dry-run only; refused with --execute)")
    parser.add_argument("--pin-file", type=pathlib.Path, default=DEFAULT_PIN_PATH, help="Path to kernel-contract/PIN.json")
    parser.add_argument("--keycloak-url", default="https://keycloak.zentrale.svc.cluster.local:8443", help="Keycloak HTTPS base URL (via HTTPS_PROXY from keycloak_proxy.py; CA & creds are always cluster-attested)")
    parser.add_argument("--kernel-api-url", help="Optional verified cluster-FQDN HTTPS kernel operator API URL for explicit bereich.gestoppt POST /v1/stop in Step 2")
    parser.add_argument("--kernel-ca", type=pathlib.Path, help="CA PEM path required when --kernel-api-url is set")
    parser.add_argument("--synthetic-user-prefix", action="append", default=[], help="Optional opt-in synthetic username prefix eligible for pruning (default is attribute-only)")
    parser.add_argument("--preserve-user", action="append", default=[], help="Additional Keycloak username to preserve unconditionally")
    parser.add_argument("--rds-host", help="Optional RDS endpoint hostname metadata override for Step 4")
    parser.add_argument("--master-secret-arn", help="Optional RDS master secret ARN metadata override for Step 4 (never read on workstation)")
    parser.add_argument("--json", action="store_true", help="Emit deterministic JSON output")
    return parser.parse_args(argv)


def _format_human_plan(report: dict[str, Any]) -> str:
    lines = [
        f"Non-Prod Full-Cell Reset ({report['mode']}, phase={report['phase']})",
        f"  installation:    {report['installation']} (typ={report['typ']}, datenklasse={report['datenklasse']}, lebensdauer={report['lebensdauer']}, allowCellReset={report['allowCellReset']})",
        f"  generation:      {report['currentGeneration'] or '<unset>'} -> {report['nextGeneration']}",
        f"  pinGateReady:    {report['pinGateReady']}",
    ]
    if report.get("clusterAttestation"):
        lines.append(
            f"  clusterAttested: true (hostTyp={report['clusterAttestation']['typ']}, "
            f"hostGen={report['clusterAttestation']['hostGeneration'] or '<unset>'})"
        )
    else:
        lines.append("  clusterAttested: offline dry-run (live cluster attestation mandatory before --execute)")
    lines.append("Steps:")
    for step in report.get("steps", []):
        lines.append(f"  {step['step']}. [{step['id']}] {step['summary']}")
    return "\n".join(lines)


def _format_human_execution(result: dict[str, Any]) -> str:
    lines = [
        f"Non-Prod Full-Cell Reset EXECUTED (phase={result['phase']})",
        f"  installation: {result['installation']} (typ={result['typ']}, datenklasse={result['datenklasse']})",
        f"  generation:   {result['currentGeneration'] or '<unset>'} -> {result['nextGeneration']}",
    ]
    if result["phase"] == "prepare":
        q = result.get("step2_quiesce") or {}
        kc = result.get("step3_keycloak") or {}
        db = result.get("step4a_drop_databases") or {}
        lines.append(f"  step2 quiesce:  paused={len(q.get('pausedApplications') or [])} apps, scaled={len(q.get('scaledToZero') or [])} deployments")
        lines.append(f"  step3 keycloak: deleted_users={len(kc.get('deletedUsers') or [])}, deleted_groups={len(kc.get('deletedGroups') or [])}")
        lines.append(f"  step4a db drop: targets={db.get('targetDatabases')}, cleanedUp={db.get('cleanedUp')}")
        lines.append("Next actions:")
        for act in result.get("nextActions") or []:
            lines.append(f"  - {act}")
    else:
        rec = result.get("step5_reconcile") or {}
        lines.append(f"  step5a kernel app attested: {rec.get('kernelAppAttestedBeforeBootstrap')}")
        lines.append(f"  step4b db bootstrap:        cleanedUp={(rec.get('step4b_bootstrap') or {}).get('cleanedUp')}")
        lines.append(f"  step5b input attested:      {rec.get('kernelInputAttestedAfterBootstrap')}")
        lines.append(f"  step5c ready kernel:        {rec.get('readyKernelDeployments')}")
        lines.append(f"  step5c ready ctrl:          {rec.get('readyControllerDeployments')}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    execute = bool(args.execute)

    try:
        using_custom_pin = args.pin_file.resolve() != DEFAULT_PIN_PATH.resolve()
        if execute and using_custom_pin:
            raise ResetGuardError(
                "--pin-file override is forbidden with --execute (canonical repository kernel-contract/PIN.json is mandatory)"
            )
        pin_ready, pin_meta = check_kernel_generation_pin(args.pin_file)
        manifest = load_manifest_file(args.manifest, run_repo_check=True, using_custom_pin=using_custom_pin)

        if execute:
            if args.attestation_json is not None:
                raise ResetGuardError("--attestation-json is forbidden with --execute (live cluster attestation is mandatory)")
            if not args.confirm_installation:
                raise ResetGuardError("--execute requires --confirm-installation <installation>")
            if args.confirm_installation != manifest.name:
                raise ResetGuardError(
                    f"--confirm-installation {args.confirm_installation!r} does not match manifest metadata.name {manifest.name!r}"
                )
            if not args.kube_context:
                raise ResetGuardError("--execute requires explicit --kube-context <context>")
            if not manifest.kernel_ready:
                raise ResetGuardError(
                    "refused fail-closed: --execute requires spec.core.kernelReady: true (no deployed core cell to reset)"
                )
            if not pin_ready:
                raise ResetGuardError(
                    "refused fail-closed: --execute requires infra/host/chart/ci/kernel-contract/PIN.json "
                    "to set kernelGeneration: true alongside values.schema.json installation.generation"
                )
            kubectl = KubectlRunner(context=args.kube_context, kubeconfig=args.kubeconfig)
            att_obj = collect_live_cluster_attestation(kubectl)
            attested = verify_cluster_attestation(
                manifest, att_obj, next_generation=args.next_generation, phase=args.phase
            )

            if args.phase == "all":
                raise ResetGuardError(
                    "--execute requires explicit two-phase execution to prevent restarting kernel on the previous generation: "
                    "run `--execute --phase prepare` (Steps 1-4a), update spec.core.generation and run "
                    f"`TG_FILTER=./infra/cell-addons make ausrollen INSTALLATION={manifest.name}`, "
                    "then run `--execute --phase reconcile` (Steps 5a -> 4b -> 5b)"
                )

            result: dict[str, Any] = {
                "mode": "execute",
                "phase": args.phase,
                "installation": manifest.name,
                "typ": manifest.typ,
                "datenklasse": manifest.datenklasse,
                "currentGeneration": manifest.current_generation,
                "nextGeneration": args.next_generation,
                "clusterAttestation": attested,
            }

            rds_host, master_arn = _resolve_rds_metadata(
                manifest, rds_host=args.rds_host, master_secret_arn=args.master_secret_arn
            )

            if args.phase == "prepare":
                prefixes = DEFAULT_SYNTHETIC_USER_PREFIXES + tuple(args.synthetic_user_prefix)
                preserve_users = tuple(args.preserve_user)
                result["step2_quiesce"] = execute_quiesce_step(
                    kubectl,
                    manifest,
                    kernel_api_url=args.kernel_api_url,
                    kernel_ca_file=args.kernel_ca,
                    kernel_operator_token=os.environ.get("NEXUS_OPERATOR_TOKEN"),
                )
                kc_user, kc_pass = _read_keycloak_bootstrap_creds(kubectl)
                with tempfile.TemporaryDirectory(prefix="nonprod-reset-ca-") as tmp_dir:
                    ca_path = _extract_keycloak_ca(kubectl, pathlib.Path(tmp_dir) / "kc-ca.crt")
                    kc = KeycloakAdminClient(
                        base_url=args.keycloak_url,
                        realm=manifest.realm,
                        ca_file=ca_path,
                        username=kc_user,
                        password=kc_pass,
                    )
                    result["step3_keycloak"] = execute_keycloak_prune(
                        kc, manifest, synthetic_prefixes=prefixes, preserve_users=preserve_users
                    )
                result["step4a_drop_databases"] = execute_zentrale_db_recreate(
                    kubectl,
                    manifest,
                    next_generation=args.next_generation,
                    rds_host=rds_host,
                    master_secret_arn=master_arn,
                    mode="drop",
                )
                result["nextActions"] = [
                    f"Set spec.core.generation: {args.next_generation} in {args.manifest}",
                    f"TG_FILTER=./infra/cell-addons make ausrollen INSTALLATION={manifest.name}",
                    f"python3 tools/ausrollen/reset_nonprod_cell.py --manifest {args.manifest} "
                    f"--next-generation {args.next_generation} --execute --phase reconcile "
                    f"--confirm-installation {manifest.name} --kube-context {args.kube_context}",
                ]
            else:
                result["step5_reconcile"] = execute_reconcile_step(
                    kubectl,
                    manifest,
                    next_generation=args.next_generation,
                    rds_host=rds_host,
                    master_secret_arn=master_arn,
                )

            if args.json:
                print(json.dumps(result, indent=2, sort_keys=True))
            else:
                print(_format_human_execution(result))
            return 0

        # Dry-run mode (default): strictly read-only.
        attested_dict: dict[str, Any] | None = None
        if args.attestation_json is not None:
            try:
                raw_att = json.loads(args.attestation_json.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise ResetGuardError(f"failed to read --attestation-json ({args.attestation_json}): {exc}") from exc
            if not isinstance(raw_att, dict):
                raise ResetGuardError(f"--attestation-json ({args.attestation_json}) must be a JSON object")
            att_obj = parse_cluster_attestation_objects(
                raw_att.get("hostApp"),
                raw_att.get("kernelApp"),
                raw_att.get("kernelInputConfigMap"),
                kernel_replicas=raw_att.get("kernelReplicas") if isinstance(raw_att.get("kernelReplicas"), int) else None,
                kernel_input_parts=raw_att.get("kernelInputParts") if isinstance(raw_att.get("kernelInputParts"), dict) else None,
            )
            attested_dict = verify_cluster_attestation(
                manifest, att_obj, next_generation=args.next_generation, phase=args.phase
            )
        elif args.kube_context:
            kubectl = KubectlRunner(context=args.kube_context, kubeconfig=args.kubeconfig)
            att_obj = collect_live_cluster_attestation(kubectl)
            attested_dict = verify_cluster_attestation(
                manifest, att_obj, next_generation=args.next_generation, phase=args.phase
            )
        else:
            validate_generation_without_cluster(manifest, next_generation=args.next_generation, phase=args.phase)

        plan = build_reset_plan(
            manifest,
            next_generation=args.next_generation,
            phase=args.phase,
            pin_ready=pin_ready,
            pin_meta=pin_meta,
            attestation=attested_dict,
        )
        if args.json:
            print(json.dumps(plan, indent=2, sort_keys=True))
        else:
            print(_format_human_plan(plan))
        return 0

    except ResetGuardError as exc:
        print(f"error (guard refused): {exc}", file=sys.stderr)
        return 2
    except (ResetExecutionError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        print(f"error (execution failed): {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
