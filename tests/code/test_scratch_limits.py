"""Tests for cluster-scratch-limits (SOP-132): each customer user's /scratch limit on a node, run by ./cluster
apply and the quick sync. xfs_quota is a stand-in that keeps the limits in a dict."""

import importlib.machinery
import importlib.util
import io
import json
import os
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
PATH = os.path.join(REPO, "ansible/roles/scratch/files/cluster-scratch-limits")
loader = importlib.machinery.SourceFileLoader("cluster_scratch_limits", PATH)
spec = importlib.util.spec_from_loader(loader.name, loader)
sl = importlib.util.module_from_spec(spec)
loader.exec_module(sl)

GIB = 1024 * 1024      # KiB

# What `xfs_quota -x -c 'report -u -b -N' /scratch` prints (columns: user, used, soft, hard, warn/grace).
REPORT = """root                0          0    1048576     00 [--------]
papaya              0          0 3670016000     00 [--------]
zz01           123456          0  734003200     00 [--------]
zz03                0          0  367001600     00 [--------]
#10999              0          0    1048576     00 [--------]
"""


class FakeXfs:
    def __init__(self, report=REPORT):
        self.limits = sl.parse_report(report)
        self.commands = []

    def run(self, cmd, **kwargs):
        assert cmd[:3] == ["xfs_quota", "-x", "-c"] and cmd[4] == "/scratch", cmd
        command = cmd[3]
        self.commands.append(command)
        if command.startswith("limit -u bhard="):
            gib, user = command[len("limit -u bhard="):].split("g ")
            self.limits[user] = int(gib) * GIB
            return type("R", (), {"stdout": ""})()
        assert command == "report -u -b -N", command
        text = "".join(f"{u} 0 0 {kib} 00 [--------]\n" for u, kib in self.limits.items())
        return type("R", (), {"stdout": text})()


class ScratchLimits(unittest.TestCase):
    def sync(self, limits, xfs, existing, check=False):
        out = []
        code = sl.main(["--check"] if check else [], io.StringIO(json.dumps({"mount": "/scratch", "limits": limits})),
                       xfs.run, existing, out.append)
        return code, out

    def test_parsing_the_report(self):
        limits = sl.parse_report(REPORT)
        self.assertEqual(limits["zz01"], 700 * GIB)
        self.assertEqual(limits["papaya"], 3500 * GIB)
        self.assertNotIn("#10999", limits, "a UID without a name isn't a customer user")

    def test_a_changed_limit_is_set_and_checked(self):
        xfs = FakeXfs()
        code, out = self.sync({"zz01": 700, "zz03": 1050}, xfs, {"zz01", "zz03"})
        self.assertEqual(code, 0)
        self.assertEqual(out, ["zz03: /scratch limit 350 GiB -> 1050 GiB"])
        self.assertIn("limit -u bhard=1050g zz03", xfs.commands)
        self.assertEqual(xfs.limits["zz03"], 1050 * GIB)
        self.assertEqual(xfs.commands[-1], "report -u -b -N", "it reads the limits back afterwards")

    def test_settled_means_silent_and_no_limit_command(self):
        xfs = FakeXfs()
        self.assertEqual(self.sync({"zz01": 700, "zz03": 350}, xfs, {"zz01", "zz03"}), (0, []))
        self.assertEqual(xfs.commands, ["report -u -b -N"])

    def test_a_user_without_a_limit_yet_gets_one(self):
        xfs = FakeXfs()
        code, out = self.sync({"kx47": 3500}, xfs, {"kx47"})
        self.assertEqual(out, ["kx47: /scratch limit 0 GiB -> 3500 GiB"])

    def test_others_limits_are_left_alone(self):
        xfs = FakeXfs()
        self.sync({"zz01": 350}, xfs, {"zz01"})
        self.assertEqual(xfs.limits["papaya"], 3500 * GIB)
        self.assertEqual(xfs.limits["root"], GIB)

    def test_check_reports_and_changes_nothing(self):
        xfs = FakeXfs()
        code, out = self.sync({"zz03": 1050}, xfs, {"zz03"}, check=True)
        self.assertEqual((code, out), (0, ["zz03: /scratch limit 350 GiB -> 1050 GiB"]))
        self.assertEqual(xfs.limits["zz03"], 350 * GIB)

    def test_a_user_with_no_account_here_is_skipped_and_the_run_fails(self):
        xfs = FakeXfs()
        code, out = self.sync({"nw11": 700, "zz03": 1050}, xfs, {"zz03"})
        self.assertEqual(code, 1)
        self.assertNotIn("nw11", xfs.limits)
        self.assertEqual(xfs.limits["zz03"], 1050 * GIB, "the others are still done")
        self.assertTrue(out[-1].startswith("FAILED: no account on this machine for nw11"))

    def test_in_a_preview_a_new_account_is_just_reported(self):
        code, out = self.sync({"nw11": 700}, FakeXfs(), set(), check=True)
        self.assertEqual(code, 0)
        self.assertEqual(len(out), 1)

    def test_a_limit_that_doesnt_stick_fails_the_run(self):
        xfs = FakeXfs()
        real = xfs.run
        xfs.run = lambda cmd, **kw: real(cmd, **kw) if "report" in cmd[3] else type("R", (), {"stdout": ""})()
        with self.assertRaises(sl.NotSettled):
            self.sync({"zz03": 1050}, xfs, {"zz03"})

    def test_the_numbers_come_from_the_config_layers(self):
        """What the role hands this tool: clusterlib.config.scratch_limits (own GPUs, company's if lower, the node's
        at most; 0 GPUs is 1 GiB, since an XFS limit of 0 means none)."""
        import sys
        sys.path.insert(0, REPO)
        from clusterlib import config as cfg
        accounts = {"customers": [{"code": "c0001", "company_max_gpus": 2}, {"code": "c0002", "company_max_gpus": None}],
                    "users": [{"name": "zz01", "customer": "c0001", "max_gpus": 4},
                              {"name": "zz03", "customer": "c0002", "max_gpus": 4},
                              {"name": "zz06", "customer": "c0002", "max_gpus": 12},
                              {"name": "zz07", "customer": "c0002", "max_gpus": 0}]}
        self.assertEqual(cfg.scratch_limits(accounts, 350, 10), {"zz01": 700, "zz03": 1400, "zz06": 3500, "zz07": 1})


if __name__ == "__main__":
    unittest.main()
