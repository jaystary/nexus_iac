{{- /* Pre-DDL bytecode guard shared by rule-store-slice1-ddl (wave 1) and rule-store-t6-ddl (wave 2):
     refuses any pre-3228d36 rule-store-ddl image querying superuser-only pg_user_mapping (case-insensitive;
     intentionally fails closed even on docstring mentions) before opening any RDS connection so zero partial
     DDL can be written. Walks module globals, classes, functions, __wrapped__, defaults, and nested code objects. */ -}}
{{- define "ruleStore.rdsSafePreflight" -}}
import importlib, os, re, sys
from urllib.parse import unquote, urlparse
def _strs(obj, seen):
    if id(obj) in seen:
        return
    seen.add(id(obj))
    if isinstance(obj, str):
        yield obj
    elif hasattr(obj, "co_consts"):
        for c in obj.co_consts:
            yield from _strs(c, seen)
    elif isinstance(obj, type):
        for v in vars(obj).values():
            yield from _strs(v, seen)
    else:
        for attr in ("__wrapped__", "__func__", "__code__", "__defaults__", "__kwdefaults__", "fget", "fset", "fdel", "func", "args", "keywords"):
            val = getattr(obj, attr, None)
            if val is not None:
                yield from _strs(val, seen)
        if isinstance(obj, (tuple, list, frozenset, set)):
            for x in obj:
                yield from _strs(x, seen)
        elif isinstance(obj, dict):
            for x in obj.values():
                yield from _strs(x, seen)
for _mname in ("graph_store.catalog_check", "graph_store.template_catalog_check"):
    _m = importlib.import_module(_mname)
    _seen = set()
    _all = [s for v in vars(_m).values() for s in _strs(v, _seen)]
    if any(re.search(r"\bpg_user_mapping\b", s, re.IGNORECASE) for s in _all) or not any(re.search(r"\bpg_catalog\.pg_user_mappings\b", s, re.IGNORECASE) for s in _all):
        print(f"{{ . }}: {_mname} lacks RDS-safe pg_catalog.pg_user_mappings query; rebuild image from RDS-safe catalog_check before enabling ready", file=sys.stderr)
        sys.exit(1)
{{- end -}}
