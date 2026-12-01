#!/usr/bin/env python3
"""Sleep and wake of an installation (docs/SPEC.md 7.1); a disposable rebuild (spec.wiederaufbauVon) never sleeps.

usage:
  schlaf.py vorher INSTALLATION STAND_JSON        before infra/cell-addons applies schlaf: exit 1 with named reasons,
                                                  else writes the stand to STAND_JSON
  schlaf.py leer INSTALLATION                     before infra/cell applies schlaf: waits until host Karpenter NodePools
                                                  (shared and optional normen-prover-amd64), every NodeClaim and every
                                                  Karpenter node are gone (exit 0), or 45 minutes after its own start
                                                  (exit 1); run again, it starts its clock again. The
                                                  45 minutes (Vorschlag) hold Argo CD's prune (a minute), the pool's
                                                  forced drain (terminationGracePeriod 10m) and the instances' end; the
                                                  system nodes come after it: EKS ends them at the latest 15 minutes
                                                  after their drain began, whatever the PodDisruptionBudgets
  schlaf.py wach INSTALLATION STAND_JSON START    after both units applied wach: waits until all of the stand is back
                                                  (exit 0) or the deadline (exit 1); START is the UTC epoch second taken
                                                  before the apply of infra/cell; until the second system node is
                                                  Ready the second replica of a spread service waits Pending, which it
                                                  names as a workload short of its ready replicas, not as a failure
Reads only: `aws ... describe-*`, `kubectl get`;
no model. Standard library only. The database is the RDS instance of infra/datenbank (or the restored instance
spec.datenbank.endpunkt): sleep leaves it running, waking finds it as before.
"""
import collections
import json
import pathlib
import re
import subprocess
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
BASE_GROUPS = {"system-ondemand", "steuerung-ondemand"}
SHARED = "shared"  # the NodePool of the host chart (vorlagen/karpenter/pools.yaml)
PROVER_AMD64 = "normen-prover-amd64"  # optional amd64 prover NodePool (vorlagen/core/normen.yaml)
HOST_POOLS = frozenset({SHARED, PROVER_AMD64})
QUIET = {"sleeping", "detached"}  # lifecycles of a Stream with no pod and no node (layer W33)
TAKT, FRIST = 20, 45 * 60  # seconds (Vorschlag)


class Refused(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise Refused(message)


def run(command):
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=60)
        if result.returncode:
            raise Refused(f"{' '.join(command[:4])} failed: {result.stderr.strip()[:200]}")
        return json.loads(result.stdout)
    except (subprocess.SubprocessError, ValueError) as error:
        raise Refused(f"{' '.join(command[:4])}: {type(error).__name__}") from None


def reader(cell, region):
    """The only commands the checks run: AWS describe calls and kubectl get."""
    def read(tool, *arguments):
        if tool == "aws":
            require(arguments[1].startswith("describe-"), "aws reads only")
            return run(["aws", "--region", region, "--output", "json", "--no-cli-pager", *arguments])
        require(tool == "kubectl", "unknown read")
        require(arguments[0] == "get", "kubectl reads only")
        return run(["kubectl", "--context", cell, "--request-timeout=20s", *arguments, "-o", "json"])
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


def outside(fleet, cell, pool=None):
    """Instances that are neither a node of the two groups, the NAT instance nor a Karpenter node of pool(s)."""
    allowed = {pool} if isinstance(pool, str) else (set(pool) if pool is not None else set())
    out = []
    for item in fleet:
        found = tags(item)
        if found.get("eks:nodegroup-name") in BASE_GROUPS or found.get("Name") == f"{cell}-nat":
            continue
        if allowed and found.get("karpenter.sh/nodepool") in allowed:
            continue
        what = (f"Karpenter-Knoten des Pools {found['karpenter.sh/nodepool']}" if "karpenter.sh/nodepool" in found
                else found.get("Name") or found.get("eks:nodegroup-name") or "ohne Namen")
        out.append(f"instanz: {item['InstanceId']} {what}")
    return out


def streams(read, prefix):
    """Namespace and lifecycle per Stream, from the labels the layer's boundary chart writes on its namespace."""
    out = {}
    for ns in items(read, "namespaces"):
        labels = ns["metadata"].get("labels") or {}
        if f"{prefix}/stream" in labels:
            out[labels[f"{prefix}/stream"]] = (ns["metadata"]["name"], labels.get(f"{prefix}/lifecycle"))
    return out


def pools(read):
    return {item["metadata"]["name"]: item for item in items(read, "nodepools.karpenter.sh")}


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


def datenbank(read, identifier):
    """Status of the RDS instance by its identifier; a missing instance fails the read."""
    found = read("aws", "rds", "describe-db-instances", "--db-instance-identifier", identifier)["DBInstances"]
    require(len(found) == 1, f"expected one RDS instance {identifier}, found {len(found)}")
    return found[0]["DBInstanceStatus"]


def snapshot(read, cell, fleet, apps, db, found_streams):
    """What must come back: nodes, volumes, ready workloads, the database, Argo CD revisions, the Streams' lifecycles."""
    groups = [tags(item).get("eks:nodegroup-name") for item in fleet]
    return {
        "cell": cell,
        "zeit": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "knoten": dict(collections.Counter(group for group in groups if group in BASE_GROUPS)),
        "volumes": {name(pvc): pvc["spec"]["volumeName"] for pvc in items(read, "persistentvolumeclaims", "-A")
                    if pvc.get("status", {}).get("phase") == "Bound"},
        "workloads": {f"{item['kind']} {name(item)}": item.get("status", {}).get("readyReplicas", 0)
                      for item in items(read, "deployments,statefulsets", "-A") if item["spec"].get("replicas")},
        "datenbank": {db: datenbank(read, db)},
        "argocd": revisions(apps),
        "streams": {stream: lifecycle for stream, (_, lifecycle) in found_streams.items()},
    }


def vorher(read, cell, db, prefix):
    """Reasons that refuse the sleep, and the stand to compare after waking; db is the RDS instance's identifier, prefix
    the layer's labelPrefix. Awake, the base runs on the system nodes (plus optional normen-prover-amd64 when
    governance.proverTools is active) and Streams' workloads on NodePool shared (docs/SPEC.md 4.1), so nodes of
    HOST_POOLS are allowed here and go with their pruned pools."""
    fleet = instances(read, cell)
    reasons = outside(fleet, cell, HOST_POOLS)
    found_streams = streams(read, prefix)
    for stream, (namespace, lifecycle) in sorted(found_streams.items()):
        if lifecycle not in QUIET:
            reasons.append(f"stream: {stream} ist {lifecycle}, nicht sleeping oder detached")
    namespaces = {namespace for namespace, _ in found_streams.values()}
    for pod in items(read, "pods", "-A"):
        labels = pod["metadata"].get("labels") or {}
        if (pod["metadata"]["namespace"] in namespaces and pod.get("status", {}).get("phase") not in {"Succeeded", "Failed"}
                and (labels.get("app") == "vcluster" or "vcluster.loft.sh/managed-by" in labels)):
            reasons.append(f"stream: Pod {name(pod)} läuft noch")
    if SHARED not in pools(read):
        reasons.append(f"pool: NodePool {SHARED} fehlt (schläft infra/cell-addons schon?)")
    # Karpenter copies terminationGracePeriod into a NodeClaim when it creates it; an older claim would drain without it.
    for claim in items(read, "nodeclaims.karpenter.sh"):
        if ((claim["metadata"].get("labels") or {}).get("karpenter.sh/nodepool") in HOST_POOLS
                and not claim.get("spec", {}).get("terminationGracePeriod")):
            reasons.append(f"nodeclaim: {claim['metadata']['name']} ohne terminationGracePeriod: auf den Drift-Ersatz warten")
    apps = items(read, "applications.argoproj.io", "-n", "argocd")
    for app in apps:
        if app.get("status", {}).get("operationState", {}).get("phase") == "Running":
            reasons.append(f"argocd: Application {name(app)} synchronisiert gerade")
    for budget in items(read, "poddisruptionbudgets", "-A"):
        status = budget.get("status", {})
        if status.get("expectedPods", 0) > 0 and status.get("disruptionsAllowed", 0) == 0:
            reasons.append(f"pdb: {name(budget)} erlaubt keine Unterbrechung")
    return reasons, snapshot(read, cell, fleet, apps, db, found_streams)


def leer(read, cell):
    """What still stands of Karpenter's capacity; an empty list lets infra/cell take the node groups to 0."""
    out = outside(instances(read, cell), cell)
    all_pools = pools(read)
    for pool_name in sorted(HOST_POOLS):
        found = all_pools.get(pool_name)
        if found is not None:
            out.append(f"pool: NodePool {pool_name} " + ("wird gelöscht" if found["metadata"].get("deletionTimestamp") else "besteht"))
    out += [f"nodeclaim: {claim['metadata']['name']} des Pools "
            f"{(claim['metadata'].get('labels') or {}).get('karpenter.sh/nodepool', '?')}"
            for claim in items(read, "nodeclaims.karpenter.sh")]
    return out


def offen(read, cell, stand, prefix):
    """What has not come back yet; an empty list means awake with the data of the stand."""
    out = []
    fleet = instances(read, cell)
    running = [tags(item) for item in fleet if item["State"]["Name"] == "running"]
    if not any(found.get("Name") == f"{cell}-nat" for found in running):
        out.append("nat: NAT-Instanz läuft nicht")
    counts = collections.Counter(found.get("eks:nodegroup-name") for found in running)
    out += [f"knoten: {group} {counts[group]} von {count}" for group, count in sorted(stand["knoten"].items())
            if counts[group] < count]
    # Sleep does not touch the instance; one that was available before must be available again.
    for db, before in sorted(stand["datenbank"].items()):
        now = datenbank(read, db)
        if before == "available" and now != before:
            out.append(f"datenbank: {db} {now}")
    try:
        volumes = {name(pvc): pvc["spec"].get("volumeName") for pvc in items(read, "persistentvolumeclaims", "-A")
                   if pvc.get("status", {}).get("phase") == "Bound"}
        workloads = {f"{item['kind']} {name(item)}": item.get("status", {}).get("readyReplicas", 0)
                     for item in items(read, "deployments,statefulsets", "-A")}
        apps = revisions(items(read, "applications.argoproj.io", "-n", "argocd"))
        shared = SHARED in pools(read)
        now_streams = {stream: lifecycle for stream, (_, lifecycle) in streams(read, prefix).items()}
    except Refused:
        return out + ["kubectl: Cluster nicht erreichbar (Tunnel?)"]
    if not shared:
        out.append(f"pool: NodePool {SHARED} fehlt (infra/cell-addons mit wach angewandt?)")
    out += [f"volume: {key} hat {volumes.get(key) or 'kein gebundenes PV'} statt {pv}"
            for key, pv in sorted(stand["volumes"].items()) if volumes.get(key) != pv]
    out += [f"workload: {key} bereit {workloads.get(key, 0)} von {ready}"
            for key, ready in sorted(stand["workloads"].items()) if workloads.get(key, 0) < ready]
    out += [f"argocd: {key} {apps.get(key)} statt {before}" for key, before in sorted(stand["argocd"].items())
            if not back(apps.get(key), before)]
    out += [f"stream: {stream} {now_streams.get(stream) or 'fehlt'} statt {lifecycle}"
            for stream, lifecycle in sorted(stand.get("streams", {}).items()) if now_streams.get(stream) != lifecycle]
    return out


def warten(step, done, probe, start, now=time.time, sleep=time.sleep):
    """Asks probe every TAKT seconds; exit 0 once it names nothing, exit 1 FRIST seconds after start."""
    last = None
    while True:
        try:
            missing = probe()
        except (Refused, KeyError, IndexError, TypeError) as error:
            missing = [f"lesen: {type(error).__name__}: {error}"]
        elapsed = int(now() - start)
        if missing != last:
            print(f"+{elapsed // 60}:{elapsed % 60:02d} offen: {len(missing)}", *missing, sep="\n  ")
            last = missing
        if not missing:
            print(f"{step}: {done}, {elapsed // 60} min {elapsed % 60} s nach dem Start")
            return 0
        if elapsed >= FRIST:
            print(f"{step}: Frist von {FRIST // 60} min abgelaufen, {len(missing)} Punkt(e) offen", file=sys.stderr)
            return 1
        sleep(TAKT)


def leer_warten(read, cell, now=time.time, sleep=time.sleep):
    """leer every TAKT seconds; the deadline counts from this call, so a run after a time-out has its full time again."""
    return warten("leer", "keine Karpenter-Knoten mehr", lambda: leer(read, cell), now(), now, sleep)


def wach(read, cell, stand, start, prefix, now=time.time, sleep=time.sleep):
    return warten("wach", "alles zurück", lambda: offen(read, cell, stand, prefix), start, now, sleep)


def spec_of(cell):
    sys.path.insert(0, str(HERE))
    import check  # the manifest reader of this directory, standard library only

    return check.parse_yaml((HERE / f"{cell}.yaml").read_text(encoding="utf-8"))["spec"]


def db_of(cell, spec):
    """The instance infra/zentrale/wurzel connects to (SPEC 6.7)."""
    return spec.get("datenbank", {}).get("endpunkt") or f"{cell}-zentrale"


def main(argv):
    if len(argv) == 2 and argv[0] == "leer" and re.fullmatch(r"[a-z][a-z0-9-]{0,19}[a-z0-9]", argv[1]):
        return leer_warten(reader(argv[1], spec_of(argv[1])["region"]), argv[1])
    if (len(argv) == 3 and argv[0] == "vorher" or len(argv) == 4 and argv[0] == "wach" and argv[3].isdigit()) and \
            re.fullmatch(r"[a-z][a-z0-9-]{0,19}[a-z0-9]", argv[1]):
        cell, path = argv[1], pathlib.Path(argv[2])
        spec = spec_of(cell)
        read = reader(cell, spec["region"])
        prefix = spec["workspaces"]["labelPrefix"]
        if argv[0] == "wach":
            stand = json.loads(path.read_text())
            if stand.get("cell") != cell:
                print(f"stand {path} belongs to {stand.get('cell')!r}, not {cell}", file=sys.stderr)
                return 2
            return wach(read, cell, stand, int(argv[3]), prefix)
        try:
            reasons, stand = vorher(read, cell, db_of(cell, spec), prefix)
        except (Refused, KeyError, IndexError, TypeError, ValueError, subprocess.SubprocessError) as error:
            reasons, stand = [f"lesen: {type(error).__name__}: {error}"], None
        if reasons:
            print("Schlaf verweigert:", *reasons, sep="\n  ", file=sys.stderr)
            return 1
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(stand, indent=1, sort_keys=True) + "\n")
        print(f"Schlaf frei: Stand mit {len(stand['volumes'])} Volumes, {len(stand['workloads'])} Workloads, "
              f"{len(stand['argocd'])} Applications, {len(stand['streams'])} Streams in {path}")
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
