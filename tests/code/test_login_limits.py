"""Tests for cluster-login-limits (SOP-145): each customer user's CPU, memory and task limits on the login node,
run by ./cluster apply and the quick sync. Files go in a temporary folder; systemctl is a stand-in."""

import importlib.machinery
import importlib.util
import io
import json
import os
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
PATH = os.path.join(REPO, "ansible/roles/login_node/files/cluster-login-limits")
loader = importlib.machinery.SourceFileLoader("cluster_login_limits", PATH)
spec = importlib.util.spec_from_loader(loader.name, loader)
ll = importlib.util.module_from_spec(spec)
loader.exec_module(ll)

WANT = {"cpu_percent": 400, "memory": "6G", "tasks": 512,
        "users": [{"name": "kx47", "uid": 10101, "customer": "c4821"}, {"name": "zz01", "uid": 10100, "customer": "c0001"}]}
# What the template it replaced (login-limits.conf.j2) wrote, to the byte (as found on anton, 2026-12-28).
EXPECTED = ("# Managed by Ansible (ansible/roles/login_node), SOP-145.\n"
            "# kx47 (c4821) on the login node: enough to install, edit and submit jobs.\n"
            "[Slice]\nCPUQuota=400%\nMemoryMax=6G\nMemorySwapMax=0\nTasksMax=512\n")


class LoginLimits(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.reloads = []

    def state(self, path):
        s = ll.file_state(path)
        if s:
            s["owner"] = (0, 0)           # the test runner's own files stand for root's
        return s

    def write(self, folder, path, text):
        os.makedirs(folder, exist_ok=True)
        os.chmod(folder, ll.DIR_MODE)
        with open(path, "w") as f:
            f.write(text)
        os.chmod(path, ll.FILE_MODE)

    def sync(self, want=WANT, check=False):
        out = []
        code = ll.main(["--check"] if check else [], io.StringIO(json.dumps(want)), self.dir, self.state, self.write,
                       lambda cmd, **kw: self.reloads.append(cmd), out.append)
        return code, out

    def test_each_user_gets_their_slice_limits_and_systemd_is_reloaded_once(self):
        code, out = self.sync()
        self.assertEqual((code, len(out)), (0, 2))
        with open(os.path.join(self.dir, "user-10101.slice.d", "50-cluster-login.conf")) as f:
            self.assertEqual(f.read(), EXPECTED)
        self.assertEqual(self.reloads, [["systemctl", "daemon-reload"]])

    def test_settled_means_silent_and_no_reload(self):
        self.sync()
        self.reloads.clear()
        self.assertEqual(self.sync(), (0, []))
        self.assertEqual(self.reloads, [])

    def test_a_new_limit_rewrites_every_users_file(self):
        self.sync()
        code, out = self.sync(dict(WANT, memory="8G"))
        self.assertEqual(len(out), 2)
        with open(os.path.join(self.dir, "user-10100.slice.d", "50-cluster-login.conf")) as f:
            self.assertIn("MemoryMax=8G\n", f.read())

    def test_check_reports_and_writes_nothing(self):
        code, out = self.sync(check=True)
        self.assertEqual((code, len(out)), (0, 2))
        self.assertEqual(os.listdir(self.dir), [])
        self.assertEqual(self.reloads, [])

    def test_a_user_who_is_gone_keeps_their_file(self):
        self.sync()
        self.assertEqual(self.sync(dict(WANT, users=WANT["users"][:1])), (0, []))
        self.assertTrue(os.path.exists(os.path.join(self.dir, "user-10100.slice.d", "50-cluster-login.conf")))

    def test_a_change_that_doesnt_stick_fails_the_run(self):
        with self.assertRaises(ll.NotSettled):
            ll.main([], io.StringIO(json.dumps(WANT)), self.dir, self.state, lambda *a: None, lambda *a, **k: None,
                    lambda *a: None)


if __name__ == "__main__":
    unittest.main()
