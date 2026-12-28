"""Tests for cluster-slurm-accounts (SOP-154): turning customers.yml into Slurm accounts and limits (each user's,
resolved in layers, and each company's totals), and the job tiers' queue limits."""

import importlib.machinery
import importlib.util
import os
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
PATH = os.path.join(REPO, "ansible/roles/slurm_accounts/files/cluster-slurm-accounts")
loader = importlib.machinery.SourceFileLoader("cluster_slurm_accounts", PATH)
spec = importlib.util.spec_from_loader(loader.name, loader)
sa = importlib.util.module_from_spec(spec)
loader.exec_module(sa)


def user(name, customer, status="active", gpus=4, queued=500, running=None, days=7):
    return {"name": name, "customer": customer, "status": status, "max_gpus": gpus, "max_queued_jobs": queued,
            "max_running_jobs": running, "max_job_days": days}


WANT = {
    "cluster": "main", "admins": ["papaya"],
    "customers": [{"code": "c0001", "company_max_gpus": 2, "company_max_queued_jobs": None,
                   "company_max_running_jobs": None},
                  {"code": "c4821", "company_max_gpus": None, "company_max_queued_jobs": 900,
                   "company_max_running_jobs": 20}],
    "users": [user("zz01", "c0001"), user("zz04", "c0001", status="suspended"),
              user("kx47", "c4821", gpus=6, queued=50, running=3, days=2)],
    "qos": {"part-gpu-high": {"GrpSubmit": "10", "MaxSubmitPU": 3},          # Ansible may hand numbers over as text
            "part-gpu-debug": {"MaxSubmitPU": 1, "GrpTRES": 2, "MaxTRES": 1}},
}


def fake_sacctmgr(outputs):
    def run(*args):
        return outputs.get(args[1], "")
    return run


SETTLED = {
    "cluster": "main\n",
    "account": "admin\nc0001\nc4821\nroot\n",
    "user": "papaya|Administrator\nroot|Administrator\nzz01|None\nzz04|None\nkx47|None\n",
    "assoc": "root||||||||\nadmin||||||||\nc0001||gres/gpu=2||||||\nc4821|||||||900|20\nadmin|papaya|||||||\n"
             "c0001|zz01|gres/gpu=4|gres/gpu=4|500||7-00:00:00||\n"
             "c0001|zz04|gres/gpu=4|gres/gpu=4|0|0|7-00:00:00||\n"
             "c4821|kx47|gres/gpu=6|gres/gpu=6|50|3|2-00:00:00||\n",
    "qos": "normal|||||\ncust-c0001|||||NoDecay\npart-gpu-high|10|3|||DenyOnLimit\n"
           "part-gpu-debug||1|gres/gpu=2|gres/gpu=1|DenyOnLimit\n",
}


class Plan(unittest.TestCase):
    def steps(self, outputs, want=WANT):
        return sa.plan(want, sa.read_current("main", fake_sacctmgr(outputs)))

    def test_empty_slurm_gets_everything(self):
        descriptions = [d for d, _ in self.steps({})]
        self.assertEqual(descriptions[0], "add cluster main")
        for expected in ("add account admin", "add account c0001", "add account c4821", "add admin papaya",
                         "user papaya: Slurm administrator", "add user zz01 to c0001", "add user kx47 to c4821",
                         "add QOS part-gpu-high", "add QOS part-gpu-debug"):
            self.assertIn(expected, descriptions)
        self.assertIn("account c0001: company totals: gpus no limit -> 2", descriptions)

    def test_the_tiers_qos_come_before_anything_else(self):
        # slurm.conf names them: they must exist before slurmctld reads it.
        descriptions = [d for d, _ in self.steps({})]
        qos = [i for i, d in enumerate(descriptions) if "QOS" in d]
        others = [i for i, d in enumerate(descriptions) if "QOS" not in d and d != "add cluster main"]
        self.assertLess(max(qos), min(others))

    def test_settled_slurm_needs_nothing(self):
        self.assertEqual(self.steps(SETTLED), [])

    def test_each_users_limits(self):
        kx47 = [a for d, a in self.steps({}) if d.startswith("user kx47")][0]
        for setting in ("GrpTRES=gres/gpu=6", "MaxTRESPerJob=gres/gpu=6", "MaxSubmitJobs=50", "MaxJobs=3",
                        "MaxWall=2-00:00:00"):
            self.assertIn(setting, kx47)
        zz01 = [a for d, a in self.steps({}) if d.startswith("user zz01")][0]
        self.assertIn("MaxJobs=-1", zz01)                      # null: no limit on running jobs
        self.assertIn("MaxWall=7-00:00:00", zz01)

    def test_company_totals(self):
        c4821 = [a for d, a in self.steps({}) if d.startswith("account c4821")][0]
        self.assertIn("GrpTRES=gres/gpu=-1", c4821)
        self.assertIn("GrpSubmitJobs=900", c4821)
        self.assertIn("GrpJobs=20", c4821)

    def test_suspended_users_can_run_nothing(self):
        zz04 = [a for d, a in self.steps({}) if d.startswith("user zz04")][0]
        self.assertIn("MaxSubmitJobs=0", zz04)
        self.assertIn("MaxJobs=0", zz04)

    def test_the_tiers_queue_limits(self):
        high = [a for d, a in self.steps({}) if d.startswith("QOS part-gpu-high")][0]
        for setting in ("Flags=DenyOnLimit", "GrpSubmitJobs=10", "MaxSubmitJobsPerUser=3"):
            self.assertIn(setting, high)
        debug = [a for d, a in self.steps({}) if d.startswith("QOS part-gpu-debug")][0]
        for setting in ("MaxSubmitJobsPerUser=1", "GrpTRES=gres/gpu=2", "MaxTRESPerJob=gres/gpu=1"):
            self.assertIn(setting, debug)

    def test_a_qos_that_lost_deny_on_limit_gets_it_back(self):
        outputs = dict(SETTLED, qos=SETTLED["qos"].replace("part-gpu-high|10|3|||DenyOnLimit", "part-gpu-high|10|3|||"))
        [(description, args)] = self.steps(outputs)
        self.assertIn("refuse jobs over a limit", description)
        self.assertIn("Flags=DenyOnLimit", args)

    def test_a_changed_limit_is_one_modify(self):
        outputs = dict(SETTLED, assoc=SETTLED["assoc"].replace("c4821|kx47|gres/gpu=6|gres/gpu=6|50|3|2-00:00:00||",
                                                               "c4821|kx47|gres/gpu=2|gres/gpu=2|50|3|7-00:00:00||"))
        [(description, args)] = self.steps(outputs)
        self.assertIn("gpus 2 -> 6", description)
        self.assertIn("max_days 7 -> 2", description)
        self.assertEqual(args[:6], ["modify", "user", "where", "name=kx47", "account=c4821", "cluster=main"])

    def test_customer_limit_removed(self):
        want = dict(WANT, customers=[dict(WANT["customers"][0], company_max_gpus=None), WANT["customers"][1]])
        [(description, args)] = self.steps(SETTLED, want)
        self.assertEqual(description, "account c0001: company totals: gpus 2 -> no limit")
        self.assertIn("GrpTRES=gres/gpu=-1", args)

    def test_an_account_slurm_knows_but_not_on_this_cluster_is_added_before_its_users(self):
        outputs = dict(SETTLED, assoc="\n".join(line for line in SETTLED["assoc"].splitlines()
                                                if not line.startswith("c4821|")) + "\n")
        self.assertIn("c4821", SETTLED["account"], "the account itself is still known to Slurm")
        descriptions = [d for d, _ in self.steps(outputs)]
        self.assertIn("add account c4821", descriptions)
        self.assertLess(descriptions.index("add account c4821"), descriptions.index("add user kx47 to c4821"))

    def test_users_who_left_are_never_deleted(self):
        outputs = dict(SETTLED, assoc=SETTLED["assoc"] + "c0001|gone|gres/gpu=4|gres/gpu=4|0|0|||\n")
        self.assertEqual(self.steps(outputs), [])

    def test_parsing(self):
        self.assertEqual(sa.gpu_limit("cpu=4,gres/gpu=2"), 2)
        self.assertEqual(sa.gpu_limit(""), sa.UNLIMITED)
        self.assertEqual(sa.gpu_limit("gres/gpumem=100"), sa.UNLIMITED)
        self.assertEqual(sa.days("7-00:00:00"), 7)
        self.assertEqual(sa.days(""), sa.UNLIMITED)
        self.assertNotEqual(sa.days("1-12:00:00"), 1)           # never mistaken for whole days


class Main(unittest.TestCase):
    """main(): makes the changes, then reads Slurm again; anything left means the run failed (the quick sync runs
    no second check of its own)."""

    def run_main(self, outputs_before, outputs_after, check=False):
        import io
        import json
        reads = {"n": 0}
        changes, out = [], []

        def run(*args):
            # read_current() asks for cluster, account, user, assoc, qos: 5 reads, then 5 more after the changes
            reads["n"] += 1
            return (outputs_before if reads["n"] <= 5 else outputs_after).get(args[1], "")
        code = sa.main(["--check"] if check else [], io.StringIO(json.dumps(WANT)), run, changes.append, out.append)
        return code, changes, out, reads["n"]

    def test_a_change_that_sticks(self):
        before = dict(SETTLED, assoc=SETTLED["assoc"].replace("c4821|kx47|gres/gpu=6|gres/gpu=6", "c4821|kx47|gres/gpu=4|gres/gpu=4"))
        code, changes, out, reads = self.run_main(before, SETTLED)
        self.assertEqual(code, 0)
        self.assertEqual(out, ["user kx47 (c4821): gpus 4 -> 6, gpus_per_job 4 -> 6"])
        self.assertEqual(len(changes), 1)
        self.assertEqual(reads, 10, "it read Slurm again after the change")

    def test_a_change_that_doesnt_stick_fails_the_run(self):
        before = dict(SETTLED, assoc=SETTLED["assoc"].replace("c4821|kx47|gres/gpu=6|gres/gpu=6", "c4821|kx47|gres/gpu=4|gres/gpu=4"))
        code, changes, out, reads = self.run_main(before, before)
        self.assertEqual(code, 1)
        self.assertTrue(out[-1].startswith("FAILED: not settled; still to change: user kx47"), out)

    def test_settled_reads_once_and_says_nothing(self):
        code, changes, out, reads = self.run_main(SETTLED, {})
        self.assertEqual((code, changes, out, reads), (0, [], [], 5))

    def test_check_changes_nothing_and_doesnt_read_again(self):
        code, changes, out, reads = self.run_main({}, {}, check=True)
        self.assertEqual(code, 0)
        self.assertEqual(changes, [])
        self.assertTrue(out)
        self.assertEqual(reads, 5)


if __name__ == "__main__":
    unittest.main()
