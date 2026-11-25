#!/usr/bin/env python3
"""Compare two Cells by the written check list infra/ausrollen-vergleich.yaml (spec 11, "Vergleich zweier Cells").

    vergleich.py lesen --installation INSTALLATION --out DIR               one reading per check of one Cell plus manifest.json
    vergleich.py vergleichen --a DIR --b DIR --out FILE    one row per check; exit 0 only if every check holds
    vergleich.py --check                                   schema and every command read-only

Reads only. Before anything runs, every command of the list must have one of the read-only forms below; a Secret is never
read, not even its name. Never writes to a cluster or to AWS and needs no model (Invariants 8 and 9). Standard library plus
PyYAML. The Cell's values come from its manifest and account file (infra/installationen, infra/konten); a tofu check runs through
Terragrunt in the unit infra/<root>, which sets the root's workspace and data directory for the Cell (infra/root.hcl).
"""
import argparse
import datetime
import hashlib
import importlib.util
import json
import os
import pathlib
import re
import subprocess
import sys
import uuid

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
LISTE = "infra/ausrollen-vergleich.yaml"
SCHEMA = ROOT / "infra" / "ausrollen-vergleich.schema.json"


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


installationen = _load("installationen_check", "infra/installationen/check.py")


class Refused(Exception):
    pass


NAME = re.compile(r"[a-z][a-z0-9-]{0,19}[a-z0-9]")
# Refused before a reading: they change what tofu, aws, kubectl and helm talk to, or which provider binaries tofu loads
# (TF_CLI_CONFIG_FILE carries dev_overrides). TF_REATTACH_PROVIDERS swaps the provider process, TF_LOG* writes requests
# with credentials, AWS_CA_BUNDLE trusts another CA, TF_WORKSPACE and TF_DATA_DIR choose another state (review 17.11.).
INHERITED = ("TF_CLI_ARGS", "TF_VAR_", "AWS_ENDPOINT_URL", "KUBE_", "HELM_", "TF_LOG")
ENDPOINTS = ("AWS_S3_ENDPOINT", "AWS_STS_ENDPOINT", "AWS_IAM_ENDPOINT", "AWS_DYNAMODB_ENDPOINT", "TF_CLI_CONFIG_FILE",
             "HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "TF_REATTACH_PROVIDERS", "AWS_CA_BUNDLE", "TF_WORKSPACE", "TF_DATA_DIR")
TERRAGRUNT = os.environ.get("TERRAGRUNT", "terragrunt")  # the pinned binary of infra/README.md, on PATH or named by TERRAGRUNT


def inherited(environment):
    # KUBECONFIG only as kubectl's default, where infra/tunnel.sh writes the Cell's context.
    kube = environment.get("KUBECONFIG")
    other = kube and pathlib.Path(kube).expanduser().resolve() != (pathlib.Path.home() / ".kube" / "config").resolve()
    return sorted([k for k, v in environment.items() if v and (k.startswith(INHERITED) or k.upper() in ENDPOINTS)]
                  + (["KUBECONFIG"] if other else []))


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True).stdout.strip()

# The allow-list is closed on purpose (form of tools/stand/ruecklesung.py): a new kind, path, operation or flag is a reviewed
# edit here, never an entry of the list. Review 17.11.: every form names whole what it prints, so no value can ride along.
KUBECTL_FLAGS = {"-A": False, "-n": True, "-o": True, "-l": True}  # True: the flag takes a value
# The whole paths a jsonpath may print, per kind (after .items[...]); a kind off this map is never read, so no Secret and
# no ConfigMap. A path is admitted only whole: a parent prints its children (env, args, helm values), and kubectl reads
# ['x'] as .x, so no leaf name may stand in for a path. A comma list of kinds needs the path on every kind.
COMMON = {"kind", "metadata.name", "metadata.namespace"}
_GROUPS = (
    (("namespaces",), {r"metadata.labels.pod-security\.kubernetes\.io/enforce", "metadata.uid"}),
    (("customresourcedefinitions",), {"spec.versions[*].name"}),
    (("storageclasses",), {"provisioner", "reclaimPolicy", "volumeBindingMode", "allowVolumeExpansion", "parameters.type",
                           "parameters.encrypted", "parameters.provisioningMode", "parameters.basePath", "parameters.kmsKeyId",
                           "parameters.fileSystemId"}),
    (("nodes",), {r"metadata.labels.eks\.amazonaws\.com/nodegroup", r"metadata.labels.karpenter\.sh/nodepool",
                  r"metadata.labels.node\.kubernetes\.io/instance-type"}),
    (("pods",), {r"metadata.labels.fabrik\.example\.org/capability", r"metadata.labels.fabrik\.example\.org/capability-version",
                 "spec.containers[*].image"}),
    (("jobs",), {"status.succeeded"}),
    (("deployments", "statefulsets", "daemonsets"), {"spec.template.spec.initContainers[*].image",
                                                     "spec.template.spec.containers[*].image"}),
    (("serviceaccounts",), {r"metadata.annotations.eks\.amazonaws\.com/role-arn"}),
    # Remote key names and the store's role name a path, never a value.
    (("externalsecrets",), {"spec.secretStoreRef.name", "spec.data[*].remoteRef.key", "spec.dataFrom[*].extract.key",
                            'status.conditions[?(@.type=="Ready")].reason'}),
    (("secretstores",), {"spec.provider.aws.service", "spec.provider.aws.region", "spec.provider.aws.role",
                         "spec.provider.aws.auth.jwt.serviceAccountRef.name"}),
    (("networkpolicies",), {"spec.podSelector.matchLabels", "spec.policyTypes[*]"}),
    (("ciliumnetworkpolicies",), {"spec.endpointSelector.matchLabels"}),
    (("volumesnapshotclasses",), {"driver", "deletionPolicy"}),
    (("gateways.gateway.networking.k8s.io",), {"spec.gatewayClassName", "spec.listeners[*].port",
                                               'status.conditions[?(@.type=="Programmed")].status'}),
    (("resourcequotas", "limitranges"), {"spec.hard", "spec.limits"}),
    (("clusterroles", "clusterrolebindings", "roles", "rolebindings"), {"roleRef.name", "subjects[*].kind",
                                                                       "subjects[*].namespace", "subjects[*].name"}),
    (("validatingadmissionpolicies", "validatingadmissionpolicybindings"), {"spec.policyName", "spec.failurePolicy",
                                                                           "spec.validationActions[*]"}),
    (("validatingwebhookconfigurations", "mutatingwebhookconfigurations"), {"webhooks[*].name", "webhooks[*].failurePolicy"}),
    (("applications.argoproj.io",), {"spec.project", "spec.source.repoURL", "spec.source.path", "spec.source.targetRevision",
                                     "spec.source.directory.include", "spec.sources[*].repoURL", "spec.sources[*].targetRevision",
                                     "spec.destination.server", "spec.destination.namespace",
                                     "status.sync.status", "status.health.status"}),
    (("applicationsets.argoproj.io",), {"spec.template.spec.project"}),
    (("appprojects.argoproj.io",), {"spec.sourceRepos[*]", "spec.destinations[*].server", "spec.destinations[*].namespace"}),
    (("factories.fabrik.example.org",), {"spec.mode", "spec.runtime", "spec.datenklasse", "spec.streams[*].name",
                                         "status.conditions[*].type", "status.conditions[*].status"}),
    (("nodepools.karpenter.sh",), {"spec.limits", "spec.template.spec.requirements[*].key",
                                   "spec.template.spec.requirements[*].operator", "spec.template.spec.requirements[*].values[*]"}),
)
PATHS = {kind: COMMON | paths for kinds, paths in _GROUPS for kind in kinds}
# The only filters a bracket may hold besides * and an index: they print nothing and test one declared field.
FILTERS = {'?(@.type=="Ready")', '?(@.type=="Programmed")', r"?(@.metadata.annotations.eks\.amazonaws\.com/role-arn)"}
_TOKEN = r"\.((?:\\\.|[A-Za-z0-9_/-])+)|\[(\*|\d+|\?\([^()\[\]]*\))\]"
# aws: each operation with its one flag and the one --query it may print, always --output text; --region besides.
AWS_OPS = {("eks", "describe-cluster"): ("--name", "cluster.[version,kubernetesNetworkConfig.ipFamily,accessConfig.authenticationMode]"),
           ("eks", "list-pod-identity-associations"): ("--cluster-name", "associations[].[namespace,serviceAccount]")}
AWS_FLAGS = {"--region", "--query", "--output"}
# Never, in any position: they write, run code in a Pod, copy files, stream logs or read a secret value.
FORBIDDEN = {"exec", "logs", "port-forward", "cp", "apply", "delete", "patch", "create", "edit", "scale", "rollout",
             "get-secret-value"}
PLACEHOLDERS = ("installation", "account", "region", "factory", "praefix", "registry")
# Values two Cells may share without a defect: one account holds several Cells, a Cell with registry art vorhanden pulls
# from another Cell's registry, a Factory name may repeat in each Cell. Every other name is the Cell's own.
SHARED = {"<account>", "<region>", "<factory>", "<registry>"}
# Sets a rolled-out Cell always has: an empty reading of them is a wrong command, never a finding (leerErlaubt refused).
MUST_EXIST = {"namespaces", "customresourcedefinitions", "deployments", "statefulsets", "daemonsets", "pods", "nodes"}
# What lesen and vergleichen run with, the settings every unit shares and the inputs a Cell's names and features come
# from: a proof names a commit only if these files are as committed there.
TOOL = (LISTE, "infra/ausrollen-vergleich.schema.json", "tools/ausrollen/vergleich.py", "infra/root.hcl", "infra/installationen",
        "infra/konten", "infra/external-secrets/eingabe")
TIMEOUT = 120
BOUND = 20  # items per side of a deviation in the result
# Features of a Cell from its inputs (merkmal in the schema) with a fixed set of values; esoNamensraeume are names.
FIXED = {"lebensdauer": {"wegwerf", "dauerhaft"}, "registry": {"eigen", "vorhanden"}, "grundlage": {"vor-forgejo", "argo"}}
# Every verdict a row can have; the first four hold (exit 0), the last two fail.
VERDICTS = ("gleich", "verschieden", "erklaert", "ohne-vergleich", "abweichung", "nicht-gelesen")


def _path(expr):
    """The path of one expression in canonical form (.a[*].b), or None unless it is names, [*], an index or a filter of
    FILTERS: ['x'], unions, .., * and @ are refused, since kubectl reads ['x'] as .x."""
    if not expr.startswith(".") or not re.fullmatch(f"(?:{_TOKEN})+", expr):
        return None
    out = []
    for name, bracket in re.findall(_TOKEN, expr):
        if name:
            out.append("." + name)
        elif bracket == "*" or bracket.isdigit():
            out.append("[*]")
        elif bracket in FILTERS:
            out.append(f"[{bracket}]")
        else:
            return None
    return "".join(out)


def _jsonpath(template, kinds):
    """Why a jsonpath template may print more than declared paths of its kinds, or None. A path inside a range is read with
    the range's path in front; a range must lead to a declared path and close."""
    if not re.fullmatch(r"(?:[^{}]|\{[^{}]*\})*", template):
        return "jsonpath braces do not pair"
    ranges, printed = [], 0
    for expr in (e.strip() for e in re.findall(r"\{([^{}]*)\}", template)):
        if expr == "end":
            if not ranges:
                return "jsonpath {end} without a range"
            ranges.pop()
            continue
        if re.fullmatch(r'"[^"]*"', expr):
            continue
        is_range = expr.startswith("range ")
        path = _path(expr[len("range "):].strip() if is_range else expr)
        if path is None:
            return f"jsonpath {{{expr}}} is no plain path of names, [*], an index or a declared filter"
        whole = (ranges[-1] if ranges else "") + path
        rel = re.sub(r"^\.items\[[^\]]*\]", "", whole).lstrip(".")
        for kind in kinds:
            ok = (not rel or any(p.startswith((rel + ".", rel + "[")) for p in PATHS[kind])) if is_range else rel in PATHS[kind]
            if not ok:
                return f"jsonpath {{{expr}}} reads {rel or 'the whole object'} of {kind}, which no declared path names"
        if is_range:
            ranges.append(whole)
        else:
            printed += 1
    if ranges:
        return "jsonpath range without {end}"
    return None if printed else "jsonpath prints no field"


def _kubectl(args, context):
    if args[:2] != ["--context", context] or len(args) < 3 or args[2] != "get":
        return "kubectl reads only as kubectl --context <installation> get"
    positional, outputs, i = [], [], 3
    while i < len(args):
        name, eq, value = args[i].partition("=")
        if not name.startswith("-"):
            positional.append(args[i])
        elif name not in KUBECTL_FLAGS:
            return f"kubectl flag {name} is not on the allow-list"
        elif KUBECTL_FLAGS[name]:
            if not eq:
                i += 1
                value = args[i] if i < len(args) else ""
            # A value that starts with a placeholder could become a flag once filled.
            if not value or value.startswith(("-", "<")):
                return f"kubectl flag {name} needs a value that is no flag and starts with no placeholder"
            if name == "-o":
                outputs.append(value)
        i += 1
    if len(outputs) != 1 or not (outputs[0] == "name" or outputs[0].startswith("jsonpath=")):
        return "kubectl prints only with one -o name or -o jsonpath=..."
    if not positional:
        return "kubectl get names a kind"
    kinds = positional[0].split(",")
    off = [k for k in kinds if k not in PATHS]
    if off:
        return f"kubectl kind {off[0]} is not on the allow-list"
    if any(p.startswith("<") for p in positional[1:]):
        return "a placeholder may not stand where a name or a flag starts"
    return _jsonpath(outputs[0][len("jsonpath="):], kinds) if outputs[0] != "name" else None


def _aws(args):
    op = AWS_OPS.get(tuple(args[:2]))
    if op is None:
        return f"aws reads only by one of {sorted(' '.join(op) for op in AWS_OPS)}"
    flag, query = op
    seen, i = {}, 2
    while i < len(args):
        name, eq, value = args[i].partition("=")
        if name not in AWS_FLAGS | {flag}:
            return f"aws {args[0]} {args[1]} takes no {args[i]}"
        if not eq:
            i += 1
            value = args[i] if i < len(args) else ""
        if not value or value.startswith("-") or name in seen:
            return f"aws flag {name} needs one value that is no flag"
        seen[name] = value
        i += 1
    if seen.get("--query") != query:
        return f"aws {args[0]} {args[1]} prints only --query {query}"
    return None if seen.get("--output") == "text" else "aws prints only with --output text"


def _tofu(args, root):
    unit = args[0][len("-chdir="):] if args[:1] and args[0].startswith("-chdir=") else ""
    if not unit or ".." in unit.split("/") or unit.startswith("/") or not (root / unit / "terragrunt.hcl").is_file():
        return "tofu reads only the state of a unit: tofu -chdir=<directory with terragrunt.hcl> ..."
    # Addresses only: an output prints a value, -state= reads another file, so no output and no flag at all.
    if args[1:3] != ["state", "list"]:
        return "tofu reads only with state list"
    if any(a.startswith(("-", "<")) for a in args[3:]):
        return "tofu state list takes no flag and no placeholder where an address starts"
    return None


def refusal(argv, root=ROOT, context="<installation>"):
    """Why the command is not one of the read-only forms, or None. Decided from the argv alone before anything runs, once
    for the list and once more filled with the Cell's values (context: the filled <installation>)."""
    bad = [a for a in argv if a.lower() in FORBIDDEN]
    if bad:
        return f"{bad[0]} is never run"
    tool, args = argv[0], argv[1:]
    if tool == "kubectl":
        return _kubectl(args, context)
    # Outside kubectl, where ExternalSecret and SecretStore are kinds to read, no word may name a secret; -chdir is a unit
    # (infra/external-secrets), checked exactly in _tofu.
    if any(re.search("secret", a, re.I) for a in args if not (tool == "tofu" and a.startswith("-chdir="))):
        return "a secret is never read, not even its name"
    if tool == "aws":
        return _aws(args)
    if tool == "tofu":
        return _tofu(args, root)
    return f"{tool} is not kubectl, aws or tofu"


def findings(doc, root=ROOT):
    """Everything --check reports: the schema, the read-only forms, patterns and placeholders."""
    out = installationen.validate(doc, json.loads(SCHEMA.read_text(encoding="utf-8")))
    if out:
        return out
    checked = {c["schritt"] for c in doc["pruefungen"]}
    exempt = [a["schritt"] for a in doc["ausnahmen"]]
    ids = [c["id"] for c in doc["pruefungen"]]
    out += [f"{i}: id twice" for i in sorted({i for i in ids if ids.count(i) > 1})]
    out += [f"{s}: under ausnahmen twice" for s in sorted({s for s in exempt if exempt.count(s) > 1})]
    out += [f"{s}: has a check and stands under ausnahmen" for s in sorted(checked & set(exempt))]
    for check in doc["pruefungen"]:
        reason = refusal(check["befehl"], root)
        if reason:
            out.append(f"{check['id']}: {reason}")
        for entry in check.get("erklaert", []) + ([check["leerErlaubt"]] if "leerErlaubt" in check else []):
            if entry["merkmal"] in FIXED and entry["wert"] not in FIXED[entry["merkmal"]]:
                out.append(f"{check['id']}: {entry['merkmal']} has no value {entry['wert']} ({', '.join(sorted(FIXED[entry['merkmal']]))})")
            try:
                re.compile(entry.get("muster", ""))
            except re.error as error:
                out.append(f"{check['id']}: erklaert {entry['muster']!r}: {error}")
        if "erklaert" in check and check["beziehung"] == "erwartet-verschieden":
            out.append(f"{check['id']}: erklaert cannot hold for erwartet-verschieden")
        if "leerErlaubt" in check:
            argv = check["befehl"]
            kinds = argv[4].split(",") if argv[0] == "kubectl" and len(argv) > 4 else []
            must = (["tofu state list"] if argv[0] == "tofu" and "state" in argv else []) + [k for k in kinds if k in MUST_EXIST]
            if check["beziehung"] == "erwartet-verschieden":
                out.append(f"{check['id']}: leerErlaubt cannot hold for erwartet-verschieden")
            elif must:
                out.append(f"{check['id']}: leerErlaubt on a set that must exist ({must[0]})")
        unknown = sorted(set(re.findall(r"<([a-z]+)>", " ".join(check["befehl"]))) - set(PLACEHOLDERS))
        if unknown:
            out.append(f"{check['id']}: unknown placeholder <{unknown[0]}>")
        for pattern in check["weglassen"]:
            try:
                re.compile(pattern)
            except re.error as error:
                out.append(f"{check['id']}: weglassen {pattern!r}: {error}")
    out += [f"factoryNamen {n!r}: <factory> once with text beside it" for n in doc["factoryNamen"]
            if n.count("<factory>") != 1 or n == "<factory>"]
    return out


def load(root=ROOT):
    """The check list; a single finding refuses the whole list, before anything runs."""
    try:
        doc = yaml.safe_load((root / LISTE).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        raise Refused(f"{LISTE}: {error}") from error
    found = findings(doc, root)
    if found:
        raise Refused(f"{LISTE}: " + "; ".join(found))
    return doc


def cell_values(root, cell):
    """The Cell's values from its manifest and its account file; names maps each placeholder to the Cell's own value."""
    manifest = root / "infra" / "installationen" / f"{cell}.yaml"
    if not manifest.is_file():
        raise Refused(f"no Cell input {manifest.relative_to(root)}")
    schema = json.loads((root / "infra" / "installationen" / "installation.schema.json").read_text(encoding="utf-8"))
    found = installationen.manifest_findings(sorted((root / "infra" / "installationen").glob("*.yaml")), schema)
    if found:
        raise Refused("; ".join(found))
    doc = installationen.parse_yaml(manifest.read_text(encoding="utf-8"))
    spec = doc["spec"]
    account_file = root / "infra" / "konten" / f"{spec['account']}.yaml"
    if not account_file.is_file():
        raise Refused(f"no account file {account_file.relative_to(root)} of account {spec['account']}")
    konto = installationen.parse_yaml(account_file.read_text(encoding="utf-8"))
    registry = spec.get("registry", {})
    values = {"installation": cell, "account": spec["account"], "region": spec["region"], "factory": spec["factory"],
              "registry": f"{spec['account']}.dkr.ecr.{spec['region']}.amazonaws.com", "registry_art": registry.get("art"),
              "registry_pfad": registry.get("pfad", ""), "namen": installationen.namen({"spec": spec}) if "namen" in spec else {},
              "endet": "true" if installationen.ende_grund(doc, konto) is None else "false"}
    values["praefix"] = spec.get("namen", {}).get("praefix")
    # With its path: a Cell with a registry path of its own pulls the same digests from <account>...amazonaws.com/<pfad>.
    values["registry"] = f"{values['registry']}/{values['registry_pfad']}"
    values["merkmale"] = features(root, cell, values, spec)
    return values


def features(root, cell, values, spec):
    """The Cell's features from its inputs (merkmal in the schema): what a declared difference or an expected empty reading
    may name. Read with the Cell, so a comparison judges by the inputs the reading was made with."""
    eso = root / "infra" / "external-secrets" / "eingabe" / f"{cell}.yaml"
    try:
        namespaces = list(yaml.safe_load(eso.read_text(encoding="utf-8"))["namensraeume"])
    except (OSError, yaml.YAMLError, KeyError, TypeError) as error:
        raise Refused(f"the features of {cell} need {eso.relative_to(root)} with namensraeume "
                      f"({type(error).__name__}: {error})") from error
    return {"lebensdauer": ["wegwerf" if values["endet"] == "true" else "dauerhaft"],
            "registry": [values["registry_art"]] if values.get("registry_art") else [],
            "grundlage": ["vor-forgejo" if spec.get("grundlageVorForgejo") else "argo"],
            "esoNamensraeume": sorted(namespaces)}


def names(values):
    """Placeholder to value: the account-wide names of infra/installationen/namen.json, then the Cell's own values. replace_names
    takes the Factory first, so where Cell 01's prefix equals its Factory's name a Factory form wins."""
    out = {f"<{k}>": v for k, v in values.get("namen", {}).items()}
    out.update({f"<{k}>": values[k] for k in PLACEHOLDERS if values.get(k)})
    return out


def fill(text, values):
    for key in PLACEHOLDERS:
        if f"<{key}>" in text:
            if not values.get(key):
                raise Refused(f"the Cell has no value for <{key}> in {text!r}")
            text = text.replace(f"<{key}>", values[key])
    return text


def through_terragrunt(argv):
    """tofu -chdir=<unit> ... as the same tofu command in the unit, whose Terragrunt settings choose the Cell's workspace and
    data directory (infra/root.hcl); the unit is initialised by make ausrollen-plan, so nothing is initialised here."""
    return [TERRAGRUNT, "run", "--working-dir", argv[1][len("-chdir="):], "--no-auto-init", "--non-interactive",
            "--tf-forward-stdout", "--log-level", "error", "--", *argv[2:]]


def without_userinfo(text):
    """Drops user and password from every URL (https://user:token@host/path): a repoURL may carry them, and jsonpath
    cannot cut a field, so the tool masks before a reading is written."""
    return re.sub(r"://[^/\s]*@", "://", text)


def lines(text):
    """A reading: the set of output lines with runs of blanks folded and URL credentials dropped, sorted."""
    return sorted({" ".join(without_userinfo(line).split()) for line in text.splitlines()} - {""})


def read(doc, values, out, root=ROOT, run=None):
    """Run every check for one Cell and write <id>.json and manifest.json; exit 1 if a command failed."""
    run = run or subprocess.run
    todo = [(check, [fill(a, values) for a in check["befehl"]]) for check in doc["pruefungen"]]  # refuse before running
    # A value of the Cell can turn an allowed form into a forbidden one (a Factory named secrets): check the filled argv.
    refused = [f"{c['id']}: {why}" for c, argv in todo if (why := refusal(argv, root, context=values["installation"]))]
    if refused:
        raise Refused("; ".join(refused))
    # A second run into a used directory would leave readings of two runs side by side if it is cut off.
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise Refused(f"--out {out} is not empty: each run reads into a new directory")
    out.mkdir(parents=True, exist_ok=True)
    bound = {"installation": values["installation"], "lauf": uuid.uuid4().hex, "listeSha256": digest(root)}
    head, clean = commit(root, TOOL)
    status = {}
    for check, argv in todo:
        env = {**os.environ, "AWS_IGNORE_CONFIGURED_ENDPOINT_URLS": "true", "AWS_PAGER": ""}
        if argv[0] == "tofu":
            env["INSTALLATION"] = values["installation"]
        reading = {"pruefung": check["id"], "schritt": check["schritt"], "befehl": argv, **bound}
        try:
            result = run(through_terragrunt(argv) if argv[0] == "tofu" else argv, cwd=root, env=env, capture_output=True, text=True, errors="replace", timeout=TIMEOUT, check=False)
            if result.returncode == 0:
                reading["zeilen"] = lines(result.stdout)
            else:
                reading["fehler"] = f"exit {result.returncode}: {' '.join(without_userinfo(result.stderr).split())[:300]}"
        except (OSError, subprocess.TimeoutExpired) as error:
            reading["fehler"] = f"{type(error).__name__}: {error}"[:300]
        status[check["id"]] = "fehler" if "fehler" in reading else "gelesen"
        print(f"{check['id']} {status[check['id']]}{': ' + reading['fehler'] if 'fehler' in reading else ''}", flush=True)
        (out / f"{check['id']}.json").write_text(json.dumps(reading, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    # Clean before and after the commands: a change while they ran makes the reading no evidence of the commit.
    after, still = commit(root, TOOL)
    manifest = {**bound, "gelesen": utc(), "commit": head, "sauber": bool(clean and still and after == head), "namen": names(values), "merkmale": values["merkmale"],
                "pruefungen": status}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 1 if "fehler" in status.values() else 0


def _word(value):
    """value as a whole word: no letter or digit continues it at an end that is one (a registry path ends in /)."""
    return re.compile(("(?<![A-Za-z0-9])" if value[:1].isalnum() else "") + re.escape(value)
                      + ("(?![A-Za-z0-9])" if value[-1:].isalnum() else ""))


def _factory(value, forms):
    """Where a Factory name stands as that name: a whole field (between blanks, quotes, =, :, brackets and commas, never
    after a /), or in one of the declared forms (factoryNamen: fab-<factory>, <factory>/), which start a name. Never as a
    word inside another literal (eso-probe, /eso-probe/probe), which stays as it is in both Cells."""
    v = re.escape(value)
    out = [re.compile(rf"(?<![^\s\"'=:\[{{(,])(){v}()(?![^\s\"'\]}}),:])")]
    for form in forms:
        pre, post = (re.escape(part) for part in form.split("<factory>"))
        end = "(?![A-Za-z0-9])" if form.endswith("<factory>") or form[-1:].isalnum() else ""
        out.append(re.compile(rf"(?<![A-Za-z0-9_.-])({pre}){v}({post}){end}"))
    return out


def replace_names(line, namen, forms=()):
    """The Cell's own names as placeholders: its Factory only where it stands as that name (_factory), its prefix only where
    names start with it (_prefix), every other value as a whole word; longest first."""
    if namen.get("<factory>"):
        for rx in _factory(namen["<factory>"], forms):
            line = rx.sub(r"\1<factory>\2", line)
    for placeholder, value in sorted(namen.items(), key=lambda kv: -len(kv[1])):
        if placeholder != "<factory>":
            line = (_prefix if placeholder == "<praefix>" else _word)(value).sub(placeholder, line)
    return line


def _prefix(value):
    """A prefix where names are built from it (<praefix>-..., <praefix>.x, <praefix>_x, fabrik/<praefix>, the whole name),
    never as the end or the middle of another name (eso-probe; mem_probe has its own rule in namen.json)."""
    return re.compile(rf"(?<![A-Za-z0-9_.-]){re.escape(value)}(?![A-Za-z0-9])")


def foreign(zeilen, own, other):
    """Lines that carry a name the other Cell owns and this one does not: nothing of the other Cell appears here.
    shortcut: a bare prefix equal to this Cell's Factory name (a Factory werk: werk) cannot be told apart and is not searched;
    its derived names (leases-werk, fabrik/werk) are."""
    words = [(_prefix if k == "<praefix>" else _word)(v) for k, v in other.items() if k not in SHARED and v not in own.values()]
    return [line for line in zeilen if any(w.search(line) for w in words)]


def literal(befehl):
    """The characters a jsonpath template prints by itself; a line of only these carries no field value ({.a}/{.b} with
    both fields missing prints /)."""
    template = next((a[len("jsonpath="):] for a in befehl if a.startswith("jsonpath=")), "")
    text = re.sub(r"\{[^{}]*\}", "", template) + "".join(re.findall(r'\{\s*"([^"]*)"\s*\}', template))
    return set(text.replace("\\n", "").replace("\\t", "")) - set(" \t\n")


def normalise(zeilen, check, namen, forms=()):
    out, text = set(), literal(check["befehl"])
    for line in zeilen:
        for pattern in check["weglassen"]:
            line = re.sub(pattern, "", line)
        if check["beziehung"] == "gleich-nach-namen":
            line = replace_names(line, namen, forms)
        line = " ".join(line.split())
        if line and not set(line) - {" "} <= text:
            out.add(line)
    return out


def bounded(items):
    items = sorted(items)
    return [i[:200] for i in items[:BOUND]] + ([f"(+{len(items) - BOUND} more)"] if len(items) > BOUND else [])


def digest(root=ROOT):
    """sha256 of the check list: a reading counts only against the list it was read with."""
    return hashlib.sha256((root / LISTE).read_bytes()).hexdigest()


def reading_of(directory, check, manifest):
    """The lines of one check, or why there are none; refused if the reading is of another Cell or run than its manifest."""
    path = directory / f"{check['id']}.json"
    if not path.is_file():
        return "no reading"
    try:
        reading = json.loads(path.read_text(encoding="utf-8"))
        lines = reading["fehler"] if "fehler" in reading else reading["zeilen"]
        if not isinstance(lines, str) and not (isinstance(lines, list) and all(isinstance(x, str) for x in lines)):
            raise TypeError(type(lines))
    except (OSError, ValueError, TypeError, KeyError):
        return "broken reading"
    if reading.get("installation") != manifest["installation"]:
        raise Refused(f"{path.name} is a reading of {reading.get('installation')}, its manifest of {manifest['installation']}")
    if reading.get("lauf") != manifest["lauf"]:
        raise Refused(f"{path.name} is of run {reading.get('lauf')}, its manifest of run {manifest['lauf']}")
    return lines


def utc():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def commit(root, paths):
    """(HEAD, whether these paths are as committed there, untracked ones included), or (None, None) outside git."""
    try:
        return git(root, "rev-parse", "HEAD"), not git(root, "status", "--porcelain", "--untracked-files=all", "--", *paths)
    except (OSError, subprocess.CalledProcessError):
        return None, None


def same_as_head(root, other):
    """Whether commit other exists here and holds the tool and the inputs as HEAD does (a reading's commit, checked)."""
    try:
        git(root, "cat-file", "-e", f"{other}^{{commit}}")
        git(root, "diff", "--quiet", other, "HEAD", "--", *TOOL)
        return True
    except (OSError, subprocess.CalledProcessError):
        return False


def _has(manifest, entry):
    return entry["wert"] in manifest["merkmale"].get(entry["merkmal"], [])


def explained(check, line, own, other):
    """The first declared difference that explains a line only the Cell of manifest own has: its feature has the value
    there and not in the other Cell, and its pattern matches from the start of the line."""
    return next((e for e in check.get("erklaert", []) if _has(own, e) and not _has(other, e)
                 and re.match(f"(?:{e['muster']})", line)), None)


def compare(doc, a, b, sha):
    """(the two manifests, one row per check): gleich, verschieden (an erwartet-verschieden check that really differs),
    erklaert (every line only one Cell has is a declared difference, or both readings are empty as the inputs expect),
    ohne-vergleich (two Cells of one account read the one state of its account root), abweichung or nicht-gelesen. A check
    without both readings is never equal; readings not of one run of two Cells are refused."""
    if a.resolve() == b.resolve():
        raise Refused("the same directory on both sides")
    manifests = []
    for directory in (a, b):
        try:
            manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise Refused(f"{directory}: no manifest.json of vergleich.py lesen ({error})") from error
        if not isinstance(manifest, dict) or not {"installation", "lauf", "namen", "merkmale"} <= manifest.keys() or not all(
                isinstance(v, list) and all(isinstance(x, str) for x in v) for v in manifest["merkmale"].values()):
            raise Refused(f"{directory}: manifest.json has no cell, lauf, namen and merkmale as lists; read the Cell again")
        if manifest.get("listeSha256") != sha:
            raise Refused(f"{directory}: read with another check list than {LISTE} now; read both Cells again")
        manifests.append(manifest)
    if manifests[0]["installation"] == manifests[1]["installation"]:
        raise Refused(f"both sides are readings of {manifests[0]['installation']}")
    forms = doc["factoryNamen"]
    rows = []
    for check in doc["pruefungen"]:
        row = {"schritt": check["schritt"], "pruefung": check["id"], "beziehung": check["beziehung"]}
        found = [(m, reading_of(d, check, m)) for m, d in zip(manifests, (a, b))]
        missing = [f"{m['installation']}: {r}" for m, r in found if isinstance(r, str)]
        if missing:
            rows.append({**row, "ergebnis": "nicht-gelesen", "grund": missing})
            continue
        x, y = (normalise(r, check, m["namen"], forms) for m, r in found)
        # A wrong label or namespace prints nothing with exit 0: empty is unread unless the Cell's inputs expect it.
        allowed = check.get("leerErlaubt")
        empty = [m for m, s in zip(manifests, (x, y)) if not s]
        unexpected = [f"{m['installation']}: leer" for m in empty if not (allowed and allowed["wert"] in m["merkmale"].get(allowed["merkmal"], []))]
        fremd = {m["installation"]: bounded(hits) for (m, r), other in zip(found, manifests[::-1])
                 if (hits := foreign(r, m["namen"], other["namen"]))}
        if unexpected:
            rows.append({**row, "ergebnis": "nicht-gelesen", "grund": unexpected})
        elif fremd:
            rows.append({**row, "ergebnis": "abweichung", "fremd": fremd})
        elif check["beziehung"] == "erwartet-verschieden":
            rows.append({**row, "ergebnis": "abweichung", "gemeinsam": bounded(x & y)} if x & y else {**row, "ergebnis": "verschieden"})
        elif len(empty) == 2:
            rows.append({**row, "ergebnis": "erklaert", "grund": f"both empty as {allowed['merkmal']} {allowed['wert']} expects: {allowed['grund']}"})
        elif x == y and check["befehl"][0] == "tofu" and check["schritt"] == "konto" \
                and len({m["namen"].get("<account>") for m in manifests}) == 1:
            rows.append({**row, "ergebnis": "ohne-vergleich", "grund": "both Cells are of one account and read the one state of its account root"})
        elif x == y:
            rows.append({**row, "ergebnis": "gleich"})
        else:
            sides = (("nurInA", manifests, x - y), ("nurInB", manifests[::-1], y - x))
            hits = {side: [(line, explained(check, line, own, other)) for line in sorted(lines)] for side, (own, other), lines in sides}
            left, used = {}, {}
            for side, (own, other), _ in sides:
                theirs = hits["nurInB" if side == "nurInA" else "nurInA"]
                for line, entry in hits[side]:
                    # A pair (gp3 Delete where wegwerf, Retain where dauerhaft) holds only whole: a line whose feature the
                    # check also declares for the other Cell's value needs a declared line of that value there.
                    pair = [e for e in check.get("erklaert", []) if entry and e["merkmal"] == entry["merkmal"]
                            and _has(other, e) and not _has(own, e)]
                    # The counterpart must be the same object (first field, gp3 for gp3), not any line of the pair.
                    if entry and (not pair or any(h in pair and l.split()[:1] == line.split()[:1] for l, h in theirs)):
                        used.setdefault((own["installation"], entry["merkmal"], entry["wert"], entry["grund"]), []).append(line)
                    else:
                        left.setdefault(side, []).append(line)
            erklaert = [{"installation": c, "merkmal": mk, "wert": w, "grund": g, "zeilen": bounded(z)} for (c, mk, w, g), z in used.items()]
            if left:
                rows.append({**row, "ergebnis": "abweichung", **{k: bounded(v) for k, v in left.items()},
                             **({"erklaert": erklaert} if erklaert else {})})
            else:
                rows.append({**row, "ergebnis": "erklaert", "erklaert": erklaert})
    return manifests, rows


def main(argv=None, root=ROOT):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="lint the check list; runs nothing")
    sub = ap.add_subparsers(dest="befehl")
    lesen = sub.add_parser("lesen", help="read one Cell")
    lesen.add_argument("--installation", required=True)
    lesen.add_argument("--out", required=True, type=pathlib.Path)
    vergleichen = sub.add_parser("vergleichen", help="compare two readings")
    for name in ("--a", "--b", "--out"):
        vergleichen.add_argument(name, required=True, type=pathlib.Path)
    args = ap.parse_args(argv)
    if args.check == (args.befehl is not None):
        ap.error("either --check or one of lesen, vergleichen")
    if args.check:
        try:
            doc = yaml.safe_load((root / LISTE).read_text(encoding="utf-8"))
            found = findings(doc, root)
        except (OSError, yaml.YAMLError, Refused) as error:
            found = [str(error)]
        for line in found:
            print(f"FEHLER {line}", file=sys.stderr)
        print(f"ausrollen-vergleich: {len(found)} finding(s)", file=sys.stderr)
        return 1 if found else 0
    try:
        doc = load(root)
        if args.befehl == "lesen":
            found = inherited(os.environ)
            if found:
                raise Refused(f"inherited {', '.join(found)} is not allowed")
            if not NAME.fullmatch(args.installation) or len(args.installation) > 63:
                raise Refused(f"--installation {args.installation!r} is no Cell name")
            return read(doc, cell_values(root, args.installation), args.out, root)
        beginn, sha = utc(), digest(root)
        manifests, rows = compare(doc, args.a, args.b, sha)
    except Refused as error:
        print(f"refused: {error}", file=sys.stderr)
        return 2
    cells = [m["installation"] for m in manifests]
    counts = {e: sum(r["ergebnis"] == e for r in rows) for e in VERDICTS}
    holds = all(r["ergebnis"] in VERDICTS[:4] for r in rows)
    head, clean = commit(root, TOOL)
    # A proof only if every side names the commit it ran with and ran with it unchanged: the comparison and both readings,
    # each reading's commit existing here with the same tool and inputs as HEAD.
    belegt = bool(head) and clean is True and all(
        re.fullmatch(r"[0-9a-f]{40}", str(m.get("commit"))) and m.get("sauber") is True and same_as_head(root, m["commit"])
        for m in manifests)
    ok = holds and belegt
    ergebnis = ("abweichung" if not holds else "unbelegt" if not belegt
                else "gleich" if counts["erklaert"] + counts["ohne-vergleich"] == 0 else "erklaert")
    # A proof row: which commit and list judged which two readings, when, and every declared difference it relied on.
    result = {"a": cells[0], "b": cells[1], "ergebnis": ergebnis, "ok": ok, "commit": head, "sauber": clean, "listeSha256": sha,
              "lesungen": [{k: m.get(k) for k in ("installation", "lauf", "gelesen", "commit", "sauber", "merkmale")} for m in manifests],
              "beginn": beginn, "ende": utc(), "zaehlung": counts,
              "erklaert": [{"pruefung": r["pruefung"], **{k: e[k] for k in ("installation", "merkmal", "wert", "grund")}}
                           for r in rows for e in r.get("erklaert", [])],
              "zeilen": rows}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    for r in rows:
        if r["ergebnis"] not in VERDICTS[:4]:
            print(f"{r['ergebnis']} {r['schritt']}/{r['pruefung']}", flush=True)
    if not belegt:
        print("unbelegt: the comparison or a reading names no commit, ran with uncommitted inputs, or read at a commit whose "
              "tool or inputs differ from HEAD (commit, sauber)", flush=True)
    print(f"vergleich {cells[0]} {cells[1]}: " + ", ".join(f"{n} {e}" for e, n in counts.items()), flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
