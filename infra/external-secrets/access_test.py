#!/usr/bin/env python3
"""The access rule of each Secrets Manager store, as declared data (issue #10): the role of namespace <ns> reads only
fabrik/<factory>/<installation>/<ns>/*, and every store, ExternalSecret and PushSecret of a render stays inside the prefix of
its own namespace. Fails with one line per finding when a store may read a path outside it.

    access_test.py INSTALLATION RENDER...

INSTALLATION names infra/external-secrets/eingabe/<INSTALLATION>.yaml and its manifest; each RENDER is a rendered chart of
that installation (make pre-ci passes the host chart's committed render and the release zentrale). Needs PyYAML.
"""
import pathlib
import re
import sys

import yaml

HERE = pathlib.Path(__file__).resolve().parent
RDS_MASTER = re.compile(r"^arn:aws:secretsmanager:[a-z0-9-]+:[0-9]{12}:secret:rds!db-[0-9a-f-]+-[A-Za-z0-9]{6}$")


def root_findings(tf):
    """The root grants each namespace's role its own prefix and nothing else of Secrets Manager but the RDS master."""
    out = []
    if 'ns => "fabrik/${local.spec.factory}/${local.installation}/${ns}/" }' not in tf:
        out.append("main.tf: local.praefix is not fabrik/<factory>/<installation>/<namespace>/ with its closing slash")
    if 'for_each = local.praefix\n  name     = "${local.installation}-eso-${each.key}"' not in tf:
        out.append("main.tf: aws_iam_policy.leser is not one policy per namespace of local.praefix")
    for grant in re.findall(r":secret:([^\"]*)\"", tf):
        if not (grant.startswith("${each.value}") or grant == "rds!db-*"):
            out.append(f"main.tf: a grant on secret:{grant} lies outside the namespace's prefix")
    return out


def input_findings(e):
    out, spaces = [], set(e.get("namensraeume") or {})
    for key in ("uebernahme", "erzeugen", "ecr"):
        out += [f"input {key}: {ns} is no namespace of namensraeume" for ns in (e.get(key) or {}) if ns not in spaces]
    if e.get("rdsMaster") and "zentrale" not in spaces:
        out.append("input rdsMaster: true without the namespace zentrale")
    return out


def render_findings(e, factory, docs):
    out, inst, spaces = [], e["installation"], set(e.get("namensraeume") or {})
    prefix = lambda ns: f"fabrik/{factory}/{inst}/{ns}/"  # noqa: E731
    konten = {(d["metadata"].get("namespace"), d["metadata"]["name"]): d for d in docs if d["kind"] == "ServiceAccount"}
    for d in docs:
        kind, name, ns = d["kind"], d["metadata"]["name"], d["metadata"].get("namespace")
        spec, where = d.get("spec") or {}, f"{d['kind']} {d['metadata'].get('namespace')}/{d['metadata']['name']}"
        if kind == "ClusterSecretStore":
            out.append(f"{where}: a cluster store reads for every namespace")
        elif kind == "SecretStore" and "aws" in spec.get("provider", {}):
            if ns not in spaces:
                out.append(f"{where}: namespace without a role in the input's namensraeume")
            ref = spec["provider"]["aws"].get("auth", {}).get("jwt", {}).get("serviceAccountRef", {})
            if ref.get("name") != "external-secrets" or ref.get("namespace", ns) != ns:
                out.append(f"{where}: authenticates as {ref}, not as its namespace's external-secrets")
            konto = konten.get((ns, "external-secrets"))
            arn = ((konto or {}).get("metadata", {}).get("annotations") or {}).get("eks.amazonaws.com/role-arn", "")
            if konto is not None and not arn.endswith(f":role/{inst}-eso-{ns}"):
                out.append(f"{where}: its ServiceAccount takes the role {arn or 'none'}, not {inst}-eso-{ns}")
        elif kind == "ExternalSecret":
            keys = [x["remoteRef"]["key"] for x in spec.get("data") or []]
            keys += [x[k]["key"] for x in spec.get("dataFrom") or [] for k in ("extract", "find") if k in x and "key" in x[k]]
            for key in keys:
                master = ns == "zentrale" and e.get("rdsMaster") and RDS_MASTER.match(key)
                if not key.startswith(prefix(ns)) and not master:
                    out.append(f"{where}: reads {key} outside {prefix(ns)}")
        elif kind == "PushSecret":
            keys = [x["remoteKey"] for x in spec.get("dataTo") or []]
            keys += [x["match"]["remoteRef"]["remoteKey"] for x in spec.get("data") or []]
            for key in keys:
                if not key.startswith(prefix(ns)) or key[len(prefix(ns)):] not in (e.get("uebernahme") or {}).get(ns, []):
                    out.append(f"{where}: writes {key}, which is not an entry of uebernahme.{ns}")
    return out


def main(argv):
    if len(argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    e = yaml.safe_load((HERE / "eingabe" / f"{argv[0]}.yaml").read_text(encoding="utf-8"))
    factory = yaml.safe_load((HERE.parent / "installationen" / f"{argv[0]}.yaml").read_text(encoding="utf-8"))["spec"]["factory"]
    docs = [d for path in argv[1:] for d in yaml.safe_load_all(pathlib.Path(path).read_text(encoding="utf-8")) if d]
    out = root_findings((HERE / "main.tf").read_text(encoding="utf-8")) + input_findings(e) + render_findings(e, factory, docs)
    if not any(d["kind"] == "SecretStore" for d in docs):
        out.append("no SecretStore in the renders: nothing was checked")
    for line in out:
        print(line)
    print(f"access rules of {argv[0]}: " + ("FAILED" if out else f"ok, {sum(d['kind'] in ('ExternalSecret', 'PushSecret') for d in docs)} objects"))
    return 1 if out else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
