#!/usr/bin/env python3
"""Sleep and wake of a permanent Cell (Spec 11, "Schlaf der Cell 01 außerhalb von Sitzungen", E23.298).

usage:
  schlaf.py vorher CELL STAND_JSON        before sleep: exit 1 with named reasons, else writes the stand to STAND_JSON
  schlaf.py wach CELL STAND_JSON START    after wake: waits until all of the stand is back (exit 0) or the deadline (exit 1);
                                          START is the UTC epoch second taken before the apply
Reads only: `aws ... describe-*`, `kubectl get`, `pgrep` (Invariant 9); no model (Invariant 8). Standard library only.
"""
import collections
import json
import pathlib
import re
import subprocess
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
BASE_GROUPS = {"system-ondemand", "m1-pilot-ondemand", "zentrale-daten-ondemand"}
FINISHED_WORKFLOW = {"Succeeded", "Failed", "Error"}
ROLE_TEST = r"node .*abnahme/unternehmen/e2e\.mjs"
HEALTHY_POSTGRES = "Cluster in healthy state"
TAKT, FRIST = 20, 45 * 60  # seconds (Vorschlag, Spec 11)


class Refused(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise Refused(message)


def run(command):
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=60)
        if result.returncode and not (command[0] == "pgrep" and result.returncode == 1):  # pgrep: 1 is no process
            raise Refused(f"{' '.join(command[:4])} failed: {result.stderr.strip()[:200]}")
        return result.stdout.split() if command[0] == "pgrep" else json.loads(result.stdout)
    except (subprocess.SubprocessError, ValueError) as error:
        raise Refused(f"{' '.join(command[:4])}: {type(error).__name__}") from None


def reader(cell, region):
    """The only commands the checks run: AWS describe calls, kubectl get, pgrep."""
    def read(tool, *arguments):
        if tool == "aws":
            require(arguments[1].startswith("describe-"), "aws reads only")
            return run(["aws", "--region", region, "--output", "json", "--no-cli-pager", *arguments])
        if tool == "kubectl":
            require(arguments[0] == "get", "kubectl reads only")
            return run(["kubectl", "--context", cell, "--request-timeout=20s", *arguments, "-o", "json"])
        require(tool == "pgrep", "unknown read")
        return run(["pgrep", *arguments])
    return read


def tags(item):
    return {tag["Key"]: tag["Value"] for tag in item.get("Tags", [])}


def instances(read, cell):
    vpcs = read("aws", "ec2", "describe-vpcs", "--filters", f"Name=tag:Name,Values={cell}")["Vpcs"]
    require(len(vpcs) == 1, f"expected one VPC named {cell}, found {len(vpcs)}")
    found = read("aws", "ec2", "describe-instances", "--filters", f"Name=vpc-id,Values={vpcs[0]['VpcId']}",
                 "Name=instance-state-name,Values=pending,running")
    return [item for reservation in found["Reservations"] for item in reservation["Instances"]]


def items(read, *arguments):
    return read("kubectl", "get", *arguments)["items"]


def name(item):
    meta = item["metadata"]
    return f"{meta['namespace']}/{meta['name']}" if meta.get("namespace") else meta["name"]


def revisions(apps):
    """Revision, sync and health status per Application; the revision is the commit Argo CD read from Forgejo."""
    out = {}
    for app in apps:
        sync = app.get("status", {}).get("sync", {})
        out[name(app)] = [sync.get("revision") or sync.get("revisions"), sync.get("status"),
                          app.get("status", {}).get("health", {}).get("status")]
    return out


def back(now, before):
    """Same revision; sync and health as before or better."""
    return (now is not None and now[0] == before[0] and now[1] in {before[1], "Synced"}
            and now[2] in {before[2], "Healthy"})


def snapshot(read, cell, fleet, apps):
    """What must come back: nodes, volumes, ready workloads and databases, Argo CD revisions."""
    groups = [tags(item).get("eks:nodegroup-name") for item in fleet]
    return {
        "cell": cell,
        "zeit": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "knoten": dict(collections.Counter(group for group in groups if group in BASE_GROUPS)),
        "volumes": {name(pvc): pvc["spec"]["volumeName"] for pvc in items(read, "persistentvolumeclaims", "-A")
                    if pvc.get("status", {}).get("phase") == "Bound"},
        "workloads": {f"{item['kind']} {name(item)}": item.get("status", {}).get("readyReplicas", 0)
                      for item in items(read, "deployments,statefulsets", "-A") if item["spec"].get("replicas")},
        "postgres": {name(item): [item.get("status", {}).get("readyInstances", 0), item.get("status", {}).get("phase")]
                     for item in items(read, "clusters.postgresql.cnpg.io", "-A")},
        "argocd": revisions(apps),
    }


def vorher(read, cell):
    """Reasons that refuse the sleep, and the stand to compare after waking."""
    reasons = []
    fleet = instances(read, cell)
    for item in fleet:
        found = tags(item)
        if found.get("eks:nodegroup-name") in BASE_GROUPS or found.get("Name") == f"{cell}-nat":
            continue
        what = (f"Karpenter-Knoten des Pools {found['karpenter.sh/nodepool']}" if "karpenter.sh/nodepool" in found
                else found.get("Name") or found.get("eks:nodegroup-name") or "ohne Namen")
        reasons.append(f"instanz: {item['InstanceId']} {what}")
    for workflow in items(read, "workflows.argoproj.io", "-n", "bau-ci"):
        phase = workflow.get("status", {}).get("phase")
        if phase not in FINISHED_WORKFLOW:
            reasons.append(f"bau-ci: Workflow {name(workflow)} {phase or 'ohne Phase'}")
    for pod in items(read, "pods", "-n", "fab-pilot"):
        if "-x-stream-" in pod["metadata"]["name"] and pod.get("status", {}).get("phase") in {"Pending", "Running"}:
            reasons.append(f"task: Pod {name(pod)} {pod['status']['phase']}")
    if read("pgrep", "-f", ROLE_TEST):
        reasons.append("rollentest: infra/zentrale/abnahme/unternehmen/e2e.mjs läuft auf diesem Rechner")
    apps = items(read, "applications.argoproj.io", "-n", "argocd")
    for app in apps:
        if app.get("status", {}).get("operationState", {}).get("phase") == "Running":
            reasons.append(f"argocd: Application {name(app)} synchronisiert gerade")
    for budget in items(read, "poddisruptionbudgets", "-A"):
        status = budget.get("status", {})
        if status.get("expectedPods", 0) > 0 and status.get("disruptionsAllowed", 0) == 0:
            meta = budget["metadata"]
            cnpg = "cnpg.io/cluster" in meta.get("labels", {}) or any(
                owner.get("apiVersion", "").startswith("postgresql.cnpg.io/") for owner in meta.get("ownerReferences", []))
            hint = " (CNPG: postgresWartung: true in der Eingabe der Zentrale, Spec 10)" if cnpg else ""
            reasons.append(f"pdb: {name(budget)} erlaubt keine Unterbrechung{hint}")
    return reasons, snapshot(read, cell, fleet, apps)


def offen(read, cell, stand):
    """What has not come back yet; an empty list means awake with the data of the stand."""
    out = []
    fleet = instances(read, cell)
    running = [tags(item) for item in fleet if item["State"]["Name"] == "running"]
    if not any(found.get("Name") == f"{cell}-nat" for found in running):
        out.append("nat: NAT-Instanz läuft nicht")
    counts = collections.Counter(found.get("eks:nodegroup-name") for found in running)
    out += [f"knoten: {group} {counts[group]} von {count}" for group, count in sorted(stand["knoten"].items())
            if counts[group] < count]
    try:
        volumes = {name(pvc): pvc["spec"].get("volumeName") for pvc in items(read, "persistentvolumeclaims", "-A")
                   if pvc.get("status", {}).get("phase") == "Bound"}
        workloads = {f"{item['kind']} {name(item)}": item.get("status", {}).get("readyReplicas", 0)
                     for item in items(read, "deployments,statefulsets", "-A")}
        clusters = items(read, "clusters.postgresql.cnpg.io", "-A")
        apps = revisions(items(read, "applications.argoproj.io", "-n", "argocd"))
    except Refused:
        return out + ["kubectl: Cluster nicht erreichbar (Tunnel?)"]
    out += [f"volume: {key} hat {volumes.get(key) or 'kein gebundenes PV'} statt {pv}"
            for key, pv in sorted(stand["volumes"].items()) if volumes.get(key) != pv]
    out += [f"workload: {key} bereit {workloads.get(key, 0)} von {ready}"
            for key, ready in sorted(stand["workloads"].items()) if workloads.get(key, 0) < ready]
    postgres = {name(item): item.get("status", {}) for item in clusters}
    for key, (ready, phase) in sorted(stand["postgres"].items()):
        status = postgres.get(key, {})
        # Healthy is required only of a cluster the stand recorded healthy, like sync and health of Argo CD.
        if status.get("readyInstances", 0) < ready or phase == HEALTHY_POSTGRES and status.get("phase") != HEALTHY_POSTGRES:
            out.append(f"postgres: {key} {status.get('phase', 'fehlt')}, bereit {status.get('readyInstances', 0)} von {ready}")
    out += [f"argocd: {key} {apps.get(key)} statt {before}" for key, before in sorted(stand["argocd"].items())
            if not back(apps.get(key), before)]
    return out


def wach(read, cell, stand, start, now=time.time, sleep=time.sleep):
    last = None
    while True:
        try:
            missing = offen(read, cell, stand)
        except (Refused, KeyError, IndexError, TypeError) as error:
            missing = [f"lesen: {type(error).__name__}: {error}"]
        elapsed = int(now() - start)
        if missing != last:
            print(f"+{elapsed // 60}:{elapsed % 60:02d} offen: {len(missing)}", *missing, sep="\n  ")
            last = missing
        if not missing:
            print(f"wach: alles zurück, {elapsed // 60} min {elapsed % 60} s nach dem Start des Apply")
            return 0
        if elapsed >= FRIST:
            print(f"wach: Frist von {FRIST // 60} min abgelaufen, {len(missing)} Punkt(e) offen", file=sys.stderr)
            return 1
        sleep(TAKT)


def region_of(cell):
    sys.path.insert(0, str(HERE))
    import check  # the manifest reader of this directory, standard library only

    return check.parse_yaml((HERE / f"{cell}.yaml").read_text(encoding="utf-8"))["spec"]["region"]


def main(argv):
    if (len(argv) == 3 and argv[0] == "vorher" or len(argv) == 4 and argv[0] == "wach" and argv[3].isdigit()) and \
            re.fullmatch(r"(bau|exp|prod)-[a-z]{2}(-[a-z]+)+-[0-9]+-[0-9]{2}", argv[1]):
        cell, path = argv[1], pathlib.Path(argv[2])
        read = reader(cell, region_of(cell))
        if argv[0] == "wach":
            stand = json.loads(path.read_text())
            if stand.get("cell") != cell:
                print(f"stand {path} belongs to {stand.get('cell')!r}, not {cell}", file=sys.stderr)
                return 2
            return wach(read, cell, stand, int(argv[3]))
        try:
            reasons, stand = vorher(read, cell)
        except (Refused, KeyError, IndexError, TypeError, ValueError, subprocess.SubprocessError) as error:
            reasons, stand = [f"lesen: {type(error).__name__}: {error}"], None
        if reasons:
            print("Schlaf verweigert:", *reasons, sep="\n  ", file=sys.stderr)
            return 1
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(stand, indent=1, sort_keys=True) + "\n")
        print(f"Schlaf frei: Stand mit {len(stand['volumes'])} Volumes, {len(stand['workloads'])} Workloads, "
              f"{len(stand['argocd'])} Applications in {path}")
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
