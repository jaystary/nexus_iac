#!/usr/bin/env python3
"""Read-only renderer and manifest verifier for compiled schema and declarativeSync bundle ConfigMaps.

Reads a bound adapter bundle directory (`schema-bundle.json` plus optional dataset JSON files under
`catalogs/`, `entities/`, or `bundles/`), validates 1:1 parity against all `catalogs[]` and
`entities[declarativeSync == true]` entries in `schema-bundle.json` and verifies declared `catalogDigest`
and `version` parity plus `declarativeSync` safety invariants fail-closed. Foreign-key topological
ordering and cycle checks are enforced directly at runtime by `schema-pg-adapter sync-bundles`.

Never mutates cluster state itself; operators apply rendered manifests via Server-Side Apply
(`k apply --server-side --field-manager=stage-enterprise-bundles -f -`) so ConfigMaps above 256 KiB do
not hit Kubernetes's `last-applied-configuration` annotation size cap.

Minimal 0-dataset fixtures emit only `schemaConfigMap` and skip `catalogConfigMap` cleanly.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import re
import sys
import unicodedata
from typing import Any

import yaml

KEY_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
DNS_SUBDOMAIN_RE = re.compile(r"^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?(\.[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?)*$")
ADAPTER_NAME_RE = re.compile(r"^[a-z]([a-z0-9-]{0,30}[a-z0-9])?$")
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
# Safe margin under Kubernetes's 1 MiB etcd object limit after YAML/JSON envelope overhead.
MAX_CONFIGMAP_BYTES = 900 * 1024
DATASET_SUBDIRS = ("catalogs", "entities", "bundles")


class StageError(ValueError):
    """Fail-closed validation error while staging schema and declarativeSync bundles."""


def _validate_filename(name: str, label: str) -> str:
    if not isinstance(name, str) or not KEY_RE.fullmatch(name) or name == "." or name.startswith(".."):
        raise StageError(
            f"{label}: invalid ConfigMap key/filename {name!r} "
            "(must match ^[A-Za-z0-9._-]{1,128}$ and must not be '.' or start with '..')"
        )
    return name


def _validate_k8s_name(name: str, label: str) -> str:
    if not isinstance(name, str) or len(name) > 253 or not DNS_SUBDOMAIN_RE.fullmatch(name):
        raise StageError(f"{label}: invalid Kubernetes ConfigMap name {name!r}")
    return name


def _safe_child(base_dir: pathlib.Path, rel_path: pathlib.Path, label: str) -> pathlib.Path:
    """Resolve rel_path strictly inside base_dir, rejecting symlinks and path traversal."""
    base_resolved = base_dir.resolve()
    candidate = base_dir / rel_path
    cur = base_dir
    for part in rel_path.parts:
        if part in ("", ".", ".."):
            raise StageError(f"{label}: forbidden path component {part!r} in {rel_path.as_posix()!r}")
        cur = cur / part
        if cur.is_symlink():
            raise StageError(f"{label}: symbolic link refused at {cur}")
    resolved = candidate.resolve()
    try:
        resolved.relative_to(base_resolved)
    except ValueError as exc:
        raise StageError(f"{label}: path escapes bundle directory: {rel_path.as_posix()!r}") from exc
    return resolved


def _read_json(path: pathlib.Path, label: str) -> tuple[str, dict[str, Any]]:
    if not path.is_file():
        raise StageError(f"{label}: missing file {path}")
    raw = path.read_text(encoding="utf-8")
    try:
        doc = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise StageError(f"{label}: invalid JSON in {path}: {exc}") from exc
    if not isinstance(doc, dict):
        raise StageError(f"{label}: expected top-level JSON object in {path}")
    return raw, doc


def _nfc_sha256_hex(text: str) -> str:
    """SHA-256 over NFC-normalized UTF-8 to match OpenTofu's sha256() string normalization."""
    return hashlib.sha256(unicodedata.normalize("NFC", text).encode("utf-8")).hexdigest()


def _compute_bundle_digest(schema_file: str, schema_raw: str, sorted_entries: list[tuple[str, str]]) -> str:
    """Compute canonical bundle digest over schemaFile and sorted dataset keys, matching infra/cell-addons/host.tf."""
    payload = {
        "catalogs": [
            {"file": unicodedata.normalize("NFC", fname), "sha256": _nfc_sha256_hex(raw)}
            for fname, raw in sorted(sorted_entries, key=lambda pair: pair[0])
        ],
        "schemaFile": unicodedata.normalize("NFC", schema_file),
        "schemaSha256": _nfc_sha256_hex(schema_raw),
    }
    encoded = json.dumps(payload, separators=(",", ":"), sort_keys=True, ensure_ascii=False).encode("utf-8")
    return f"sha256:{hashlib.sha256(encoded).hexdigest()}"


def load_adapter_from_manifest(manifest_path: pathlib.Path) -> dict[str, Any]:
    """Extract the single kind: schema-pg-rds adapter spec from an installation manifest."""
    try:
        raw_yaml = manifest_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise StageError(f"{manifest_path}: cannot read manifest: {exc}") from exc
    try:
        doc = yaml.safe_load(raw_yaml)
    except yaml.YAMLError as exc:
        raise StageError(f"{manifest_path}: invalid YAML: {exc}") from exc
    if not isinstance(doc, dict) or not isinstance(doc.get("spec"), dict):
        raise StageError(f"{manifest_path}: invalid installation manifest")
    core = doc["spec"].get("core")
    adapters = core.get("adapters") if isinstance(core, dict) else []
    if not isinstance(adapters, list):
        raise StageError(f"{manifest_path}: spec.core.adapters must be a list")
    rds_adapters = [a for a in adapters if isinstance(a, dict) and a.get("kind") == "schema-pg-rds"]
    if len(rds_adapters) != 1:
        raise StageError(
            f"{manifest_path}: expected exactly 1 kind: schema-pg-rds adapter, found {len(rds_adapters)}"
        )
    adapter = rds_adapters[0]
    adapter_name = adapter.get("name")
    if not isinstance(adapter_name, str) or not adapter_name:
        raise StageError(f"{manifest_path}: schema-pg-rds adapter missing non-empty string 'name'")
    rds = adapter.get("rds")
    if not isinstance(rds, dict):
        raise StageError(f"{manifest_path}: schema-pg-rds adapter missing rds block")
    schema_cm = rds.get("schemaConfigMap")
    if not isinstance(schema_cm, str) or not schema_cm:
        raise StageError(f"{manifest_path}: schema-pg-rds adapter missing non-empty string rds.schemaConfigMap")
    schema_file = rds.get("schemaFile", "schema-bundle.json")
    if not isinstance(schema_file, str) or not schema_file:
        raise StageError(f"{manifest_path}: rds.schemaFile must be a non-empty string")
    return {
        "adapter": adapter_name,
        "schemaConfigMap": schema_cm,
        "schemaFile": schema_file,
        "catalogConfigMap": rds.get("catalogConfigMap"),
        "catalogFile": rds.get("catalogFile"),
    }


def _collect_declared_datasets(schema_doc: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Collect declared datasets from schema-bundle.json catalogs[] and entities[declarativeSync == true]."""
    declared: dict[str, dict[str, Any]] = {}

    catalog_specs = schema_doc.get("catalogs")
    if catalog_specs is None:
        catalog_specs = []
    if not isinstance(catalog_specs, list):
        raise StageError("schema-bundle.json: 'catalogs' must be a list")
    for idx, cspec in enumerate(catalog_specs):
        if not isinstance(cspec, dict):
            raise StageError(f"schema-bundle.json catalogs[{idx}] must be an object")
        cat_id = cspec.get("catalog")
        cat_ver = cspec.get("version")
        cat_digest = cspec.get("catalogDigest")
        if not isinstance(cat_id, str) or not cat_id:
            raise StageError(f"schema-bundle.json catalogs[{idx}] missing non-empty 'catalog'")
        if not isinstance(cat_ver, str) or not cat_ver:
            raise StageError(f"schema-bundle.json catalogs[{idx}] ({cat_id}) missing non-empty 'version'")
        if not isinstance(cat_digest, str) or not DIGEST_RE.fullmatch(cat_digest):
            raise StageError(f"schema-bundle.json catalogs[{idx}] ({cat_id}) invalid catalogDigest {cat_digest!r}")
        if cat_id in declared:
            raise StageError(f"schema-bundle.json contains duplicate dataset id {cat_id!r}")
        _validate_filename(f"{cat_id}.json", f"catalog[{cat_id}]")
        declared[cat_id] = {
            "kind": "catalog",
            "version": cat_ver,
            "catalogDigest": cat_digest,
        }

    entity_specs = schema_doc.get("entities")
    if entity_specs is None:
        entity_specs = []
    if not isinstance(entity_specs, list):
        raise StageError("schema-bundle.json: 'entities' must be a list")
    for idx, espec in enumerate(entity_specs):
        if not isinstance(espec, dict):
            raise StageError(f"schema-bundle.json entities[{idx}] must be an object")
        if espec.get("declarativeSync") is not True:
            continue
        schema_name = espec.get("schema")
        table_name = espec.get("table")
        if not isinstance(schema_name, str) or not schema_name or not isinstance(table_name, str) or not table_name:
            raise StageError(f"schema-bundle.json entities[{idx}] (declarativeSync) missing 'schema'/'table'")
        sync_id = espec.get("syncId")
        dataset_id = sync_id if isinstance(sync_id, str) and sync_id else f"{schema_name}.{table_name}"
        if dataset_id in declared:
            raise StageError(f"schema-bundle.json contains duplicate dataset id {dataset_id!r}")
        # Mirror nexus_v2 EntitySpec::validate_integrity() fail-closed guards for declarativeSync entities.
        if espec.get("classification") != "normal":
            raise StageError(
                f"schema-bundle.json entity {dataset_id!r}: declarativeSync requires classification == 'normal' "
                f"(got {espec.get('classification')!r})"
            )
        if espec.get("person") is True:
            raise StageError(f"schema-bundle.json entity {dataset_id!r}: declarativeSync refuses person entities")
        row_rules = espec.get("rowRules")
        if isinstance(row_rules, dict) and (row_rules.get("write") or []):
            raise StageError(
                f"schema-bundle.json entity {dataset_id!r}: declarativeSync entity must be read-only (rowRules.write must be empty)"
            )
        _validate_filename(f"{dataset_id}.json", f"entity[{dataset_id}]")
        opt_ver = espec.get("version")
        opt_digest = espec.get("catalogDigest")
        if opt_digest is not None and (not isinstance(opt_digest, str) or not DIGEST_RE.fullmatch(opt_digest)):
            raise StageError(f"schema-bundle.json entity {dataset_id!r}: invalid catalogDigest {opt_digest!r}")
        declared[dataset_id] = {
            "kind": "entity",
            "version": opt_ver if isinstance(opt_ver, str) and opt_ver else None,
            "catalogDigest": opt_digest,
        }

    return declared


def _discover_dataset_files(bundle_dir: pathlib.Path) -> dict[str, tuple[str, str, dict[str, Any]]]:
    """Scan catalogs/, entities/, and bundles/ under bundle_dir for dataset JSON files without following symlinks."""
    discovered: dict[str, tuple[str, str, dict[str, Any]]] = {}
    for subdir_name in DATASET_SUBDIRS:
        subdir = bundle_dir / subdir_name
        if subdir.is_symlink():
            raise StageError(f"{subdir_name}/: symbolic link refused at {subdir}")
        if not subdir.is_dir():
            continue
        for entry in sorted(subdir.rglob("*")):
            if entry.is_symlink():
                raise StageError(f"{subdir_name}/: symbolic link refused at {entry}")
            if not entry.is_file():
                continue
            rel = entry.relative_to(bundle_dir)
            rel_posix = rel.as_posix()
            if not rel_posix.endswith(".json"):
                raise StageError(f"{subdir_name}/: unexpected non-JSON file {rel_posix!r}")
            safe_path = _safe_child(bundle_dir, rel, rel_posix)
            raw, doc = _read_json(safe_path, rel_posix)
            ds_id = doc.get("catalog")
            if not isinstance(ds_id, str) or not ds_id:
                raise StageError(f"{rel_posix}: missing non-empty string 'catalog' dataset identifier")
            if ds_id in discovered:
                raise StageError(
                    f"duplicate dataset file for {ds_id!r}: both {discovered[ds_id][0]!r} and {rel_posix!r}"
                )
            discovered[ds_id] = (rel_posix, raw, doc)
    return discovered


def stage_bundles(
    bundle_dir: pathlib.Path,
    *,
    adapter_name: str,
    schema_configmap: str,
    schema_file: str = "schema-bundle.json",
    catalog_configmap: str | None = None,
) -> dict[str, Any]:
    """Validate and assemble deterministic ConfigMap objects for an enterprise RDS adapter."""
    if not ADAPTER_NAME_RE.fullmatch(adapter_name):
        raise StageError(f"adapter: invalid schema-pg-rds adapter name {adapter_name!r}")
    _validate_k8s_name(schema_configmap, "schemaConfigMap")
    _validate_filename(schema_file, "schemaFile")
    if catalog_configmap is not None:
        _validate_k8s_name(catalog_configmap, "catalogConfigMap")

    if not bundle_dir.is_dir():
        raise StageError(f"bundle directory does not exist: {bundle_dir}")

    schema_path = _safe_child(bundle_dir, pathlib.Path("schema-bundle.json"), "schema-bundle.json")
    schema_raw, schema_doc = _read_json(schema_path, "schema-bundle.json")
    if schema_doc.get("schema") != "nexus-schema-bundle/v1":
        raise StageError(
            f"schema-bundle.json: expected schema 'nexus-schema-bundle/v1', got {schema_doc.get('schema')!r}"
        )
    schema_digest = schema_doc.get("schemaDigest")
    if not isinstance(schema_digest, str) or not DIGEST_RE.fullmatch(schema_digest):
        raise StageError(f"schema-bundle.json: invalid schemaDigest {schema_digest!r}")

    schema_bytes = len(schema_raw.encode("utf-8"))
    if schema_bytes > MAX_CONFIGMAP_BYTES:
        raise StageError(
            f"schema-bundle.json ({schema_bytes} bytes) exceeds safe ConfigMap limit ({MAX_CONFIGMAP_BYTES} bytes)"
        )

    declared = _collect_declared_datasets(schema_doc)
    discovered = _discover_dataset_files(bundle_dir)

    missing = sorted(set(declared) - set(discovered))
    if missing:
        raise StageError(
            f"missing dataset JSON file(s) declared in schema-bundle.json: {', '.join(missing)}"
        )
    orphans = sorted(set(discovered) - set(declared))
    if orphans:
        orphan_paths = [discovered[ds][0] for ds in orphans]
        raise StageError(
            f"undeclared orphan dataset JSON file(s) not referenced by schema-bundle.json: {', '.join(orphan_paths)}"
        )

    for ds_id, meta in declared.items():
        rel_posix, _raw, doc = discovered[ds_id]
        if meta["version"] is not None and doc.get("version") != meta["version"]:
            raise StageError(
                f"{rel_posix}: version {doc.get('version')!r} does not match schema-bundle.json {meta['version']!r}"
            )
        if meta["catalogDigest"] is not None and doc.get("catalogDigest") != meta["catalogDigest"]:
            raise StageError(
                f"{rel_posix}: catalogDigest {doc.get('catalogDigest')!r} "
                f"does not match schema-bundle.json {meta['catalogDigest']!r}"
            )

    sorted_entries: list[tuple[str, str]] = []
    catalog_data: dict[str, str] = {}
    catalog_total_bytes = 0
    for ds_id in sorted(declared):
        fname = _validate_filename(f"{ds_id}.json", f"dataset[{ds_id}]")
        _, raw, _ = discovered[ds_id]
        sorted_entries.append((fname, raw))
        catalog_data[fname] = raw
        catalog_total_bytes += len(fname.encode("utf-8")) + len(raw.encode("utf-8"))

    if catalog_total_bytes > MAX_CONFIGMAP_BYTES:
        raise StageError(
            f"combined catalog ConfigMap payload ({catalog_total_bytes} bytes) exceeds safe limit "
            f"({MAX_CONFIGMAP_BYTES} bytes)"
        )

    if declared and catalog_configmap is None:
        catalog_configmap = "enterprise-catalog-bundle"
    if catalog_configmap is not None and catalog_configmap == schema_configmap:
        raise StageError("catalogConfigMap must be distinct from schemaConfigMap")

    namespace = f"adapter-{adapter_name}"
    bundle_digest = _compute_bundle_digest(schema_file, schema_raw, sorted_entries)
    common_labels = {
        "app.kubernetes.io/managed-by": "nexus-stage-enterprise-bundles",
        "app.kubernetes.io/instance": adapter_name,
    }
    common_annotations = {
        "fabrik.example.org/bundle-digest": bundle_digest,
        "fabrik.example.org/schema-digest": schema_digest,
    }

    manifests: list[dict[str, Any]] = [
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {
                "name": schema_configmap,
                "namespace": namespace,
                "labels": dict(common_labels),
                "annotations": dict(common_annotations),
            },
            "data": {schema_file: schema_raw},
        }
    ]
    if declared:
        manifests.append(
            {
                "apiVersion": "v1",
                "kind": "ConfigMap",
                "metadata": {
                    "name": catalog_configmap,
                    "namespace": namespace,
                    "labels": dict(common_labels),
                    "annotations": dict(common_annotations),
                },
                "data": catalog_data,
            }
        )

    return {
        "adapter": adapter_name,
        "namespace": namespace,
        "schemaConfigMap": schema_configmap,
        "schemaFile": schema_file,
        "schemaDigest": schema_digest,
        "catalogConfigMap": catalog_configmap if declared else None,
        "datasets": [f"{ds_id}.json" for ds_id in sorted(declared)],
        "bundleDigest": bundle_digest,
        "manifests": manifests,
    }


def verify_manifest_alignment(staged: dict[str, Any], manifest_cfg: dict[str, Any]) -> list[str]:
    """Verify an installation manifest aligns with the staged schema and declarativeSync bundles."""
    errors: list[str] = []
    if manifest_cfg["schemaConfigMap"] != staged["schemaConfigMap"]:
        errors.append(
            f"schemaConfigMap mismatch: manifest has {manifest_cfg['schemaConfigMap']!r}, "
            f"staged has {staged['schemaConfigMap']!r}"
        )
    if manifest_cfg["schemaFile"] != staged["schemaFile"]:
        errors.append(
            f"schemaFile mismatch: manifest has {manifest_cfg['schemaFile']!r}, "
            f"staged has {staged['schemaFile']!r}"
        )
    datasets = staged["datasets"]
    m_cat_cm = manifest_cfg.get("catalogConfigMap")
    m_cat_file = manifest_cfg.get("catalogFile")
    if not datasets:
        if m_cat_cm:
            errors.append(
                f"bundle declares 0 datasets, so no catalogConfigMap is emitted; "
                f"omit rds.catalogConfigMap ({m_cat_cm!r}) in manifest"
            )
        if m_cat_file:
            errors.append(
                f"bundle declares 0 datasets, but manifest sets legacy rds.catalogFile={m_cat_file!r}"
            )
    else:
        if not m_cat_cm:
            errors.append(
                f"bundle declares {len(datasets)} dataset(s) ({', '.join(datasets)}), "
                "but manifest omits rds.catalogConfigMap"
            )
        elif m_cat_cm != staged["catalogConfigMap"]:
            errors.append(
                f"catalogConfigMap mismatch: manifest has {m_cat_cm!r}, "
                f"staged has {staged['catalogConfigMap']!r}"
            )
        elif m_cat_file is not None:
            if len(datasets) > 1 or m_cat_file != datasets[0]:
                errors.append(
                    f"manifest sets legacy single-file rds.catalogFile={m_cat_file!r}, "
                    f"but bundle declares {len(datasets)} dataset(s) ({', '.join(datasets)}); "
                    "omit rds.catalogFile to run domain-neutral wave-2 sync-bundles"
                )
    return errors


def render_yaml(manifests: list[dict[str, Any]]) -> str:
    return yaml.safe_dump_all(manifests, sort_keys=False, allow_unicode=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--bundle-dir",
        type=pathlib.Path,
        required=True,
        help="Path to bound adapter directory containing schema-bundle.json and optional dataset subdirectories.",
    )
    parser.add_argument(
        "--manifest",
        type=pathlib.Path,
        help="Installation manifest (infra/installationen/<installation>.yaml) to derive adapter and ConfigMap names.",
    )
    parser.add_argument("--adapter", help="Adapter name (namespace becomes adapter-<adapter>).")
    parser.add_argument("--schema-configmap", help="Schema ConfigMap name (default from --manifest or enterprise-schema-bundle).")
    parser.add_argument("--schema-file", help="Schema filename key inside schemaConfigMap (default schema-bundle.json).")
    parser.add_argument("--catalog-configmap", help="Catalog ConfigMap name (default from --manifest or enterprise-catalog-bundle).")
    parser.add_argument("--out", type=pathlib.Path, help="Write rendered ConfigMap YAML to path instead of stdout.")
    parser.add_argument("--json-summary", action="store_true", help="Print JSON summary (datasets, bundleDigest) instead of YAML.")
    parser.add_argument(
        "--verify-manifest",
        action="store_true",
        help="Fail closed if --manifest rds.catalogConfigMap / rds.catalogFile does not align with the staged bundles.",
    )
    args = parser.parse_args(argv)

    try:
        manifest_cfg: dict[str, Any] | None = None
        if args.manifest is not None:
            manifest_cfg = load_adapter_from_manifest(args.manifest)
        elif args.verify_manifest:
            raise StageError("--verify-manifest requires --manifest")

        adapter = args.adapter or (manifest_cfg["adapter"] if manifest_cfg else None)
        if not adapter:
            raise StageError("either --manifest or --adapter is required")
        schema_cm = args.schema_configmap or (manifest_cfg["schemaConfigMap"] if manifest_cfg else "enterprise-schema-bundle")
        schema_file = args.schema_file or (manifest_cfg["schemaFile"] if manifest_cfg else "schema-bundle.json")
        catalog_cm = args.catalog_configmap or (manifest_cfg["catalogConfigMap"] if manifest_cfg else None)

        staged = stage_bundles(
            args.bundle_dir,
            adapter_name=adapter,
            schema_configmap=schema_cm,
            schema_file=schema_file,
            catalog_configmap=catalog_cm,
        )
        if args.verify_manifest and manifest_cfg is not None:
            errs = verify_manifest_alignment(staged, manifest_cfg)
            if errs:
                for err in errs:
                    print(f"stage_enterprise_bundles: {err}", file=sys.stderr)
                return 1

        if args.json_summary:
            summary = {k: v for k, v in staged.items() if k != "manifests"}
            rendered = json.dumps(summary, indent=2, sort_keys=True) + "\n"
        else:
            rendered = render_yaml(staged["manifests"])

        if args.out is not None:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(rendered, encoding="utf-8")
        else:
            sys.stdout.write(rendered)
    except StageError as exc:
        print(f"stage_enterprise_bundles: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
