#!/usr/bin/env python3
"""Guard against data loss: vorher and wach of schlaf.py against the objects an installation has (the RDS instance of
infra/datenbank, no in-cluster database). The reads are fixed answers in the shape the AWS CLI and kubectl return; any
other read fails like a kubectl get of a kind the cluster does not serve."""

import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import schlaf  # noqa: E402

CELL = "nordwind"


def node(group, state="running"):
    return {"InstanceId": f"i-{group}", "State": {"Name": state}, "Tags": [{"Key": "eks:nodegroup-name", "Value": group}]}


def installation():
    """An awake installation: two node groups, the NAT instance, Argo CD, a bound volume, the Zentrale, RDS available."""
    nat = {"InstanceId": "i-nat", "State": {"Name": "running"}, "Tags": [{"Key": "Name", "Value": f"{CELL}-nat"}]}
    return {
        "describe-vpcs": {"Vpcs": [{"VpcId": "vpc-1"}]},
        "describe-instances": {"Reservations": [{"Instances": [node("system-ondemand"), node("steuerung-ondemand"), nat]}]},
        "describe-db-instances": {"DBInstances": [{"DBInstanceIdentifier": f"{CELL}-zentrale", "DBInstanceStatus": "available"}]},
        "applications.argoproj.io": {"items": [{"metadata": {"namespace": "argocd", "name": "host"},
                                                "status": {"sync": {"revision": "abc", "status": "Synced"},
                                                           "health": {"status": "Healthy"}}}]},
        "poddisruptionbudgets": {"items": [{"metadata": {"namespace": "zentrale", "name": "keycloak"},
                                            "status": {"expectedPods": 2, "disruptionsAllowed": 1}}]},
        "persistentvolumeclaims": {"items": [{"metadata": {"namespace": "zentrale", "name": "forgejo"},
                                              "spec": {"volumeName": "pv-1"}, "status": {"phase": "Bound"}}]},
        "deployments,statefulsets": {"items": [{"kind": "Deployment", "metadata": {"namespace": "zentrale", "name": "keycloak"},
                                                "spec": {"replicas": 2}, "status": {"readyReplicas": 2}}]},
    }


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
        return answers[key]
    return read


class Vorher(unittest.TestCase):
    def test_free_installation_records_the_rds_instance(self):
        calls = []
        reasons, stand = schlaf.vorher(reader(installation(), calls), CELL, f"{CELL}-zentrale")
        self.assertEqual(reasons, [])
        self.assertEqual(stand["datenbank"], {f"{CELL}-zentrale": "available"})
        self.assertEqual(stand["knoten"], {"system-ondemand": 1, "steuerung-ondemand": 1})
        self.assertEqual(stand["volumes"], {"zentrale/forgejo": "pv-1"})
        self.assertNotIn("postgres", stand)
        self.assertFalse([c for c in calls if any("cnpg" in str(a) for a in c)], "no read of an in-cluster database")

    def test_refuses_with_karpenter_node_running_sync_and_blocking_budget(self):
        answers = installation()
        karpenter = {"InstanceId": "i-k", "State": {"Name": "running"},
                     "Tags": [{"Key": "karpenter.sh/nodepool", "Value": "shared"}]}
        answers["describe-instances"]["Reservations"][0]["Instances"].append(karpenter)
        answers["applications.argoproj.io"]["items"][0]["status"]["operationState"] = {"phase": "Running"}
        answers["poddisruptionbudgets"]["items"][0]["status"]["disruptionsAllowed"] = 0
        reasons, _ = schlaf.vorher(reader(answers, []), CELL, f"{CELL}-zentrale")
        self.assertEqual([r.split(":")[0] for r in reasons], ["instanz", "argocd", "pdb"])

    def test_missing_instance_fails_the_read(self):
        with self.assertRaises(schlaf.Refused):
            schlaf.vorher(reader(installation(), []), CELL, f"{CELL}-zentrale-restored")

    def test_restored_instance_is_the_one_read(self):
        self.assertEqual(schlaf.db_of(CELL, {"datenbank": {"endpunkt": f"{CELL}-zentrale-restored"}}),
                         f"{CELL}-zentrale-restored")
        self.assertEqual(schlaf.db_of(CELL, {"datenbank": {"klasse": "db.t4g.micro"}}), f"{CELL}-zentrale")
        self.assertEqual(schlaf.db_of(CELL, {}), f"{CELL}-zentrale")


class Wach(unittest.TestCase):
    def setUp(self):
        _, self.stand = schlaf.vorher(reader(installation(), []), CELL, f"{CELL}-zentrale")

    def test_everything_back(self):
        self.assertEqual(schlaf.offen(reader(installation(), []), CELL, self.stand), [])

    def test_names_what_is_missing(self):
        answers = installation()
        answers["describe-db-instances"]["DBInstances"][0]["DBInstanceStatus"] = "stopped"
        answers["persistentvolumeclaims"]["items"][0]["spec"]["volumeName"] = "pv-2"
        answers["deployments,statefulsets"]["items"][0]["status"]["readyReplicas"] = 1
        self.assertEqual([o.split(":")[0] for o in schlaf.offen(reader(answers, []), CELL, self.stand)],
                         ["datenbank", "volume", "workload"])

    def test_asleep_cluster_is_named_not_raised(self):
        answers = installation()
        for key in ("applications.argoproj.io", "persistentvolumeclaims", "deployments,statefulsets"):
            del answers[key]
        answers["describe-instances"] = {"Reservations": []}
        self.assertEqual([o.split(":")[0] for o in schlaf.offen(reader(answers, []), CELL, self.stand)],
                         ["nat", "knoten", "knoten", "kubectl"])

    def test_wach_ends_when_all_is_back_or_at_the_deadline(self):
        clock = iter(range(0, 10 ** 6, schlaf.TAKT))
        self.assertEqual(schlaf.wach(reader(installation(), []), CELL, self.stand, 0, now=lambda: next(clock),
                                     sleep=lambda _: None), 0)
        down = installation()
        down["describe-db-instances"]["DBInstances"][0]["DBInstanceStatus"] = "rebooting"
        clock = iter(range(0, 10 ** 6, schlaf.TAKT))
        self.assertEqual(schlaf.wach(reader(down, []), CELL, self.stand, 0, now=lambda: next(clock),
                                     sleep=lambda _: None), 1)


if __name__ == "__main__":
    unittest.main()
