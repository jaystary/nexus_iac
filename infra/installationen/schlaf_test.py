#!/usr/bin/env python3
"""Guard against data loss: vorher, leer and wach of schlaf.py against the objects an installation has (docs/SPEC.md 7.1):
the two node groups, the NAT instance, a Karpenter node of NodePool shared that carries the installation's own
workloads, a sleeping Stream with its own NodePool, the RDS instance of infra/datenbank and no in-cluster database. The
reads are fixed answers in the shape the AWS CLI and kubectl return; any other read fails like a kubectl get of a kind the
cluster does not serve."""

import copy
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import schlaf  # noqa: E402

CELL = "nordwind"
PREFIX = "ws.nordwind.example.org"


def node(group, state="running"):
    return {"InstanceId": f"i-{group}", "State": {"Name": state}, "Tags": [{"Key": "eks:nodegroup-name", "Value": group}]}


def karpenter(pool):
    return {"InstanceId": f"i-{pool}", "State": {"Name": "running"}, "Tags": [{"Key": "karpenter.sh/nodepool", "Value": pool}]}


def meta(name, namespace=None, **labels):
    out = {"name": name, "labels": labels}
    if namespace:
        out["namespace"] = namespace
    return out


def workload(namespace, name, replicas):
    return {"kind": "Deployment", "metadata": meta(name, namespace), "spec": {"replicas": replicas},
            "status": {"readyReplicas": replicas}}


def budget(namespace, name):
    return {"metadata": meta(name, namespace), "status": {"expectedPods": 2, "disruptionsAllowed": 1}}


def installation():
    """Awake, as the running installation was found: the kernel, Keycloak and the workspace controller on a node of
    shared, the Stream probe asleep (its own NodePool stays, without a node)."""
    nat = {"InstanceId": "i-nat", "State": {"Name": "running"}, "Tags": [{"Key": "Name", "Value": f"{CELL}-nat"}]}
    return {
        "describe-vpcs": {"Vpcs": [{"VpcId": "vpc-1"}]},
        "describe-instances": {"Reservations": [{"Instances": [node("system-ondemand"), node("steuerung-ondemand"), nat,
                                                               karpenter("shared")]}]},
        "describe-db-instances": {"DBInstances": [{"DBInstanceIdentifier": f"{CELL}-zentrale", "DBInstanceStatus": "available"}]},
        "applications.argoproj.io": {"items": [{"metadata": {"namespace": "argocd", "name": "host"},
                                                "status": {"sync": {"revision": "sha256:abc", "status": "Synced"},
                                                           "health": {"status": "Healthy"}}}]},
        "poddisruptionbudgets": {"items": [budget("zentrale", "keycloak"), budget("core", "nexus-kernel-node"),
                                           budget("workspaces", "workspace-controller")]},
        "persistentvolumeclaims": {"items": [{"metadata": meta("forgejo-data", "zentrale"),
                                              "spec": {"volumeName": "pv-1"}, "status": {"phase": "Bound"}}]},
        "deployments,statefulsets": {"items": [workload("zentrale", "keycloak", 2), workload("core", "nexus-kernel-node", 2),
                                               workload("workspaces", "workspace-controller", 2)]},
        "nodepools.karpenter.sh": {"items": [{"metadata": meta("shared")}, {"metadata": meta("workspace-own-probe")}]},
        "nodeclaims.karpenter.sh": {"items": [{"metadata": meta("shared-x1y2z", **{"karpenter.sh/nodepool": "shared"}),
                                               "spec": {"terminationGracePeriod": "10m"}}]},
        "namespaces": {"items": [{"metadata": meta("core")}, {"metadata": meta("zentrale")},
                                 {"metadata": meta("stream-probe", **{f"{PREFIX}/stream": "probe",
                                                                      f"{PREFIX}/lifecycle": "sleeping"})}]},
        "pods": {"items": [{"metadata": meta("nexus-kernel-node-0", "core", app="nexus-kernel-node"), "status": {"phase": "Running"}},
                           {"metadata": meta("snap-1", "stream-probe", app="vcluster"), "status": {"phase": "Succeeded"}}]},
    }


def asleep():
    """What leer waits for: NodePool shared pruned, no NodeClaim, only the two groups and the NAT instance left."""
    answers = installation()
    answers["describe-instances"]["Reservations"][0]["Instances"].pop()
    answers["nodepools.karpenter.sh"]["items"] = [{"metadata": meta("workspace-own-probe")}]
    answers["nodeclaims.karpenter.sh"]["items"] = []
    return answers


def reader(answers, calls):
    def read(tool, *arguments):
        calls.append((tool, *arguments))
        key = arguments[1]  # the aws operation or the kubectl kind
        if tool == "aws" and key == "describe-db-instances":
            wanted = arguments[arguments.index("--db-instance-identifier") + 1]
            found = [i for i in answers[key]["DBInstances"] if i["DBInstanceIdentifier"] == wanted]
            if not found:
                raise schlaf.Refused(f"aws rds describe-db-instances failed: DBInstanceNotFound {wanted}")
            return {"DBInstances": found}
        if key not in answers:
            raise schlaf.Refused(f"{tool} {' '.join(arguments[:3])} failed: the server doesn't have a resource type")
        return copy.deepcopy(answers[key])
    return read


def kinds(lines):
    return [line.split(":")[0] for line in lines]


def vorher(answers, db=f"{CELL}-zentrale"):
    return schlaf.vorher(reader(answers, []), CELL, db, PREFIX)


class Vorher(unittest.TestCase):
    def test_awake_installation_with_its_shared_node_is_free(self):
        calls = []
        reasons, stand = schlaf.vorher(reader(installation(), calls), CELL, f"{CELL}-zentrale", PREFIX)
        self.assertEqual(reasons, [])
        self.assertEqual(stand["datenbank"], {f"{CELL}-zentrale": "available"})
        self.assertEqual(stand["knoten"], {"system-ondemand": 1, "steuerung-ondemand": 1})
        self.assertEqual(stand["volumes"], {"zentrale/forgejo-data": "pv-1"})
        self.assertEqual(stand["workloads"]["Deployment core/nexus-kernel-node"], 2)
        self.assertEqual(stand["streams"], {"probe": "sleeping"})
        self.assertNotIn("postgres", stand)
        self.assertFalse([c for c in calls if any("cnpg" in str(a) for a in c)], "no read of an in-cluster database")

    def test_refuses_an_awake_stream_its_pods_and_its_own_node(self):
        answers = installation()
        answers["namespaces"]["items"][2]["metadata"]["labels"][f"{PREFIX}/lifecycle"] = "active"
        answers["pods"]["items"] += [
            {"metadata": meta("vc-probe-0", "stream-probe", app="vcluster"), "status": {"phase": "Running"}},
            {"metadata": meta("job-x", "stream-probe", **{"vcluster.loft.sh/managed-by": "vc-probe"}), "status": {"phase": "Pending"}}]
        answers["describe-instances"]["Reservations"][0]["Instances"].append(karpenter("workspace-own-probe"))
        reasons, _ = vorher(answers)
        self.assertEqual(kinds(reasons), ["instanz", "stream", "stream", "stream"])
        self.assertIn("workspace-own-probe", reasons[0])

    def test_refuses_unknown_instance_running_sync_and_blocking_budget(self):
        answers = installation()
        answers["describe-instances"]["Reservations"][0]["Instances"].append({"InstanceId": "i-x", "State": {"Name": "running"}})
        answers["applications.argoproj.io"]["items"][0]["status"]["operationState"] = {"phase": "Running"}
        answers["poddisruptionbudgets"]["items"][0]["status"]["disruptionsAllowed"] = 0
        reasons, _ = vorher(answers)
        self.assertEqual(kinds(reasons), ["instanz", "argocd", "pdb"])

    def test_refuses_a_shared_claim_from_before_the_grace(self):
        answers = installation()
        del answers["nodeclaims.karpenter.sh"]["items"][0]["spec"]
        reasons, _ = vorher(answers)
        self.assertEqual(kinds(reasons), ["nodeclaim"])
        self.assertIn("shared-x1y2z", reasons[0])
        self.assertIn("Drift-Ersatz", reasons[0])

    def test_namespace_left_by_a_deleted_stream_passes(self):
        """The layer deletes a Stream only from detached and keeps its namespace with that last label (L SPEC 4.6)."""
        answers = installation()
        answers["namespaces"]["items"].append({"metadata": meta("stream-old", **{f"{PREFIX}/stream": "old",
                                                                                f"{PREFIX}/lifecycle": "detached"})})
        reasons, stand = vorher(answers)
        self.assertEqual(reasons, [])
        self.assertEqual(stand["streams"], {"old": "detached", "probe": "sleeping"})

    def test_refuses_without_pool_shared(self):
        reasons, _ = vorher(asleep())
        self.assertEqual(kinds(reasons), ["pool"])

    def test_allows_normen_prover_amd64_node_and_checks_its_grace(self):
        answers = installation()
        answers["describe-instances"]["Reservations"][0]["Instances"].append(karpenter("normen-prover-amd64"))
        answers["nodepools.karpenter.sh"]["items"].append({"metadata": meta("normen-prover-amd64")})
        answers["nodeclaims.karpenter.sh"]["items"].append({
            "metadata": meta("prover-a1b2c", **{"karpenter.sh/nodepool": "normen-prover-amd64"}),
            "spec": {"terminationGracePeriod": "10m"},
        })
        reasons, _ = vorher(answers)
        self.assertEqual(reasons, [])

        del answers["nodeclaims.karpenter.sh"]["items"][-1]["spec"]
        reasons, _ = vorher(answers)
        self.assertEqual(kinds(reasons), ["nodeclaim"])
        self.assertIn("prover-a1b2c", reasons[0])

    def test_missing_instance_fails_the_read(self):
        with self.assertRaises(schlaf.Refused):
            vorher(installation(), f"{CELL}-zentrale-restored")

    def test_restored_instance_is_the_one_read(self):
        self.assertEqual(schlaf.db_of(CELL, {"datenbank": {"endpunkt": f"{CELL}-zentrale-restored"}}),
                         f"{CELL}-zentrale-restored")
        self.assertEqual(schlaf.db_of(CELL, {"datenbank": {"klasse": "db.t4g.micro"}}), f"{CELL}-zentrale")
        self.assertEqual(schlaf.db_of(CELL, {}), f"{CELL}-zentrale")


class Leer(unittest.TestCase):
    def test_names_pool_claim_and_karpenter_node_while_they_stand(self):
        self.assertEqual(kinds(schlaf.leer(reader(installation(), []), CELL)), ["instanz", "pool", "nodeclaim"])
        answers = installation()
        answers["nodepools.karpenter.sh"]["items"][0]["metadata"]["deletionTimestamp"] = "2026-11-26T20:00:00Z"
        self.assertIn("wird gelöscht", schlaf.leer(reader(answers, []), CELL)[1])

    def test_empty_once_pruned_and_drained(self):
        self.assertEqual(schlaf.leer(reader(asleep(), []), CELL), [])

    def test_waits_for_normen_prover_amd64_pool_claim_and_node(self):
        answers = asleep()
        answers["describe-instances"]["Reservations"][0]["Instances"].append(karpenter("normen-prover-amd64"))
        answers["nodepools.karpenter.sh"]["items"].append({"metadata": meta("normen-prover-amd64")})
        answers["nodeclaims.karpenter.sh"]["items"].append({
            "metadata": meta("prover-a1b2c", **{"karpenter.sh/nodepool": "normen-prover-amd64"}),
            "spec": {"terminationGracePeriod": "10m"},
        })
        out = schlaf.leer(reader(answers, []), CELL)
        self.assertEqual(kinds(out), ["instanz", "pool", "nodeclaim"])
        self.assertIn("normen-prover-amd64", out[0])
        self.assertIn("NodePool normen-prover-amd64 besteht", out[1])
        self.assertIn("prover-a1b2c", out[2])

        answers["nodepools.karpenter.sh"]["items"][-1]["metadata"]["deletionTimestamp"] = "2026-12-01T00:00:00Z"
        self.assertIn("wird gelöscht", schlaf.leer(reader(answers, []), CELL)[1])

    def test_waits_from_its_own_start_until_empty_or_the_deadline(self):
        # A second run long after the first still gets its full time: the clock starts at the call.
        late = 10 ** 6
        clock = iter(range(late, late + 10 ** 6, schlaf.TAKT))
        self.assertEqual(schlaf.leer_warten(reader(asleep(), []), CELL, now=lambda: next(clock), sleep=lambda _: None), 0)
        asked = []
        clock = iter(range(late, late + 10 ** 6, schlaf.TAKT))
        self.assertEqual(schlaf.leer_warten(reader(installation(), asked), CELL, now=lambda: next(clock),
                                            sleep=lambda _: None), 1)
        self.assertGreater(len([c for c in asked if c[2] == "describe-instances"]), schlaf.FRIST // schlaf.TAKT - 2)


class Wach(unittest.TestCase):
    def setUp(self):
        _, self.stand = vorher(installation())

    def offen(self, answers):
        return kinds(schlaf.offen(reader(answers, []), CELL, self.stand, PREFIX))

    def test_everything_back(self):
        self.assertEqual(self.offen(installation()), [])

    def test_names_what_is_missing(self):
        answers = installation()
        answers["describe-db-instances"]["DBInstances"][0]["DBInstanceStatus"] = "stopped"
        answers["persistentvolumeclaims"]["items"][0]["spec"]["volumeName"] = "pv-2"
        answers["deployments,statefulsets"]["items"][1]["status"]["readyReplicas"] = 0
        answers["namespaces"]["items"].pop()
        self.assertEqual(self.offen(answers), ["datenbank", "volume", "workload", "stream"])

    def test_names_the_pool_until_infra_cell_addons_woke(self):
        answers = asleep()
        for item in answers["deployments,statefulsets"]["items"]:
            item["status"]["readyReplicas"] = 0
        self.assertEqual(self.offen(answers), ["pool", "workload", "workload", "workload"])

    def test_asleep_cluster_is_named_not_raised(self):
        answers = installation()
        for key in ("applications.argoproj.io", "persistentvolumeclaims", "deployments,statefulsets"):
            del answers[key]
        answers["describe-instances"] = {"Reservations": []}
        self.assertEqual(self.offen(answers), ["nat", "knoten", "knoten", "kubectl"])

    def test_wach_ends_when_all_is_back_or_at_the_deadline(self):
        clock = iter(range(0, 10 ** 6, schlaf.TAKT))
        self.assertEqual(schlaf.wach(reader(installation(), []), CELL, self.stand, 0, PREFIX, now=lambda: next(clock),
                                     sleep=lambda _: None), 0)
        down = installation()
        down["describe-db-instances"]["DBInstances"][0]["DBInstanceStatus"] = "rebooting"
        clock = iter(range(0, 10 ** 6, schlaf.TAKT))
        self.assertEqual(schlaf.wach(reader(down, []), CELL, self.stand, 0, PREFIX, now=lambda: next(clock),
                                     sleep=lambda _: None), 1)


if __name__ == "__main__":
    unittest.main()
