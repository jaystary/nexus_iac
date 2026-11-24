#!/usr/bin/env python3
"""Print spec.source.helm.valuesObject of the Argo CD Application NAME from a rendered manifest stream on stdin.

Usage: helm template ... | valuesobject.py NAME     exit 1 if no such Application or it has no valuesObject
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
            values = doc.get("spec", {}).get("source", {}).get("helm", {}).get("valuesObject")
            if isinstance(values, dict):
                print(yaml.safe_dump(values), end="")
                return 0
    print(f"valuesobject: no Application {argv[0]} with spec.source.helm.valuesObject", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
