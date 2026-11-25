#!/usr/bin/env python3
"""Print helm.valuesObject of the Argo CD Application NAME from a rendered manifest stream on stdin.

Usage: helm template ... | valuesobject.py NAME     exit 1 if no such Application or it has no valuesObject
Supports both single-source (spec.source.helm.valuesObject) and multi-source (spec.sources[*].helm.valuesObject) Applications.
make pre-ci renders a chart with the values another chart's Application passes it, so a renamed key cannot hide.
"""
import sys

import yaml


def main(argv):
    if len(argv) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    for doc in yaml.safe_load_all(sys.stdin):
        if isinstance(doc, dict) and doc.get("kind") == "Application" and doc.get("metadata", {}).get("name") == argv[0]:
            spec = doc.get("spec") or {}
            sources = spec.get("sources") if "sources" in spec else ([spec["source"]] if "source" in spec else [])
            found = [(s.get("helm") or {}).get("valuesObject") for s in (sources or []) if isinstance(s, dict) and isinstance((s.get("helm") or {}).get("valuesObject"), dict)]
            if len(found) == 1:
                print(yaml.safe_dump(found[0]), end="")
                return 0
    print(f"valuesobject: no Application {argv[0]} with a unique helm.valuesObject", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
