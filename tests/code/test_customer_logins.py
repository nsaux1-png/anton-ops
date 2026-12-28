"""Tests for cluster-customer-logins (SOP-142): each customer user's key file, login shell and expiry, run by
./cluster apply and the quick sync. Key files go to a temporary folder; passwd, shadow and usermod are
stand-ins, so nothing here touches the real machine."""

import importlib.machinery
import importlib.util
import io
import json
import os
import stat
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
PATH = os.path.join(REPO, "ansible/roles/customer_access/files/cluster-customer-logins")
loader = importlib.machinery.SourceFileLoader("cluster_customer_logins", PATH)
spec = importlib.util.spec_from_loader(loader.name, loader)
cl = importlib.util.module_from_spec(spec)
loader.exec_module(cl)

LAPTOP = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOlIa7dt5DISYUNqy1KetIR7aipepSVvgF5WjS1QB/5c alice@laptop"
PHONE = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIN5OhRbbsluoyujaa+cdoW7P4tZqqQnYfh4oOtJHdD5p alice phone"
OTHER = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIF9tLBvciwMTpraGT3H7pO85jVbd8W8G28efR+ig339I bob@desk"


def user(name, status="active", keys=(LAPTOP,)):
    return {"name": name, "status": status, "ssh_keys": list(keys)}


class FakeMachine:
    """passwd and shadow as getent prints them, a key folder, and a usermod that edits them."""

    def __init__(self, test):
        self.dir = tempfile.TemporaryDirectory()
        test.addCleanup(self.dir.cleanup)
        self.keys = self.dir.name
        self.passwd = {}
        self.shadow = {}
        self.usermods = []
        self.owner = (os.getuid(), os.getgid())

    def add(self, name, shell="/bin/bash", expiry="", key_text=None, mode=0o644):
        self.passwd[name] = [name, "x", "10100", "20000", "", f"/cluster/home/{name}", shell]
        self.shadow[name] = [name, "!!", "20000", "", "", "", "", expiry, ""]
        if key_text is not None:
            path = os.path.join(self.keys, name)
            with open(path, "w") as f:
                f.write(key_text)
            os.chmod(path, mode)

    def read(self, names, key_dir):
        current = cl.read_current(names, key_dir, passwd=self.passwd, shadow=self.shadow)
        for c in current.values():     # the test runs as itself, not root: its own files stand for root's
            if c["owner"] == self.owner:
                c["owner"] = (0, 0)
        return current

    def run(self, cmd, **kwargs):
        self.usermods.append(cmd)
        assert cmd[0] == "usermod" and cmd[1] == "-s" and cmd[3] == "-e", cmd
        name = cmd[-1]
        self.passwd[name][6] = cmd[2]
        self.shadow[name][7] = "" if cmd[4] == "" else str((__import__("datetime").date.fromisoformat(cmd[4])
                                                             - __import__("datetime").date(1970, 1, 1)).days)

    def key_file(self, name):
        path = os.path.join(self.keys, name)
        if not os.path.exists(path):
            return None
        with open(path) as f:
            return f.read()


class Logins(unittest.TestCase):
    def setUp(self):
        self.m = FakeMachine(self)
        # As root, chown to 0:0 works; as the test runner it must be skipped (the fake read maps our uid to 0).
        self._chown, self._fchown = os.chown, os.fchown
        os.chown = lambda *a, **k: None
        os.fchown = lambda *a, **k: None
        self.addCleanup(self.restore_chown)
        self._restorecon = cl.restorecon
        cl.restorecon = lambda path: None
        self.addCleanup(lambda: setattr(cl, "restorecon", self._restorecon))

    def restore_chown(self):
        os.chown, os.fchown = self._chown, self._fchown

    def sync(self, users, check=False):
        out = []
        code = cl.main(["--check"] if check else [], io.StringIO(json.dumps({"users": users})), self.m.keys,
                       self.m.read, self.m.run, out.append)
        return code, out

    def test_an_active_user_gets_exactly_their_keys_one_per_line(self):
        self.m.add("kx47")
        code, out = self.sync([user("kx47", keys=[LAPTOP, PHONE])])
        self.assertEqual(code, 0)
        self.assertEqual(out, ["kx47: key file written (2 keys)"])
        self.assertEqual(self.m.key_file("kx47"), f"{LAPTOP}\n{PHONE}\n")
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.m.keys, "kx47")).st_mode), 0o644)
        self.assertEqual(self.m.usermods, [], "shell and expiry were already right")

    def test_settled_means_silent(self):
        self.m.add("kx47", key_text=f"{LAPTOP}\n")
        self.m.add("zz04", shell="/sbin/nologin", expiry="1")
        self.assertEqual(self.sync([user("kx47"), user("zz04", "suspended")]), (0, []))

    def test_suspending_removes_the_key_file_blocks_the_shell_and_expires_the_account(self):
        self.m.add("kx47", key_text=f"{LAPTOP}\n")
        code, out = self.sync([user("kx47", "suspended")])
        self.assertEqual(code, 0)
        self.assertEqual(out, ["kx47: key file removed (suspended)",
                               "kx47: shell /bin/bash -> /sbin/nologin, expired (no login)"])
        self.assertIsNone(self.m.key_file("kx47"))
        self.assertEqual(self.m.usermods, [["usermod", "-s", "/sbin/nologin", "-e", "1970-01-02", "kx47"]])
        self.assertEqual(self.m.shadow["kx47"][7], "1", "day 1, 2 Jan 1970: day 0 is ambiguous")

    def test_removed_is_blocked_the_same_way(self):
        self.m.add("kx47", key_text=f"{LAPTOP}\n")
        self.sync([user("kx47", "removed")])
        self.assertIsNone(self.m.key_file("kx47"))
        self.assertEqual((self.m.passwd["kx47"][6], self.m.shadow["kx47"][7]), ("/sbin/nologin", "1"))

    def test_resuming_puts_everything_back(self):
        self.m.add("kx47", shell="/sbin/nologin", expiry="1")
        code, out = self.sync([user("kx47", keys=[LAPTOP, PHONE])])
        self.assertEqual(code, 0)
        self.assertEqual(out, ["kx47: key file written (2 keys)",
                               "kx47: shell /sbin/nologin -> /bin/bash, no expiry date"])
        self.assertEqual(self.m.usermods, [["usermod", "-s", "/bin/bash", "-e", "", "kx47"]])
        self.assertEqual(self.m.key_file("kx47"), f"{LAPTOP}\n{PHONE}\n")
        self.assertEqual(self.m.shadow["kx47"][7], "")

    def test_a_key_added_or_removed_rewrites_the_file(self):
        self.m.add("kx47", key_text=f"{LAPTOP}\n")
        self.assertEqual(self.sync([user("kx47", keys=[LAPTOP, PHONE])])[1], ["kx47: key file changed (2 keys)"])
        self.assertEqual(self.sync([user("kx47", keys=[PHONE])])[1], ["kx47: key file changed (1 key)"])
        self.assertEqual(self.m.key_file("kx47"), f"{PHONE}\n")

    def test_a_key_someone_slipped_in_is_taken_out(self):
        self.m.add("kx47", key_text=f"{LAPTOP}\n{OTHER}\n")
        self.sync([user("kx47")])
        self.assertEqual(self.m.key_file("kx47"), f"{LAPTOP}\n")

    def test_a_key_file_with_the_wrong_mode_is_fixed(self):
        self.m.add("kx47", key_text=f"{LAPTOP}\n", mode=0o666)
        code, out = self.sync([user("kx47")])
        self.assertEqual(out, ["kx47: key file made root's, mode 0644"])
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.m.keys, "kx47")).st_mode), 0o644)

    def test_admins_key_files_are_left_alone(self):
        self.m.add("kx47", key_text=f"{LAPTOP}\n")
        with open(os.path.join(self.m.keys, "papaya"), "w") as f:
            f.write(f"{OTHER}\n")
        self.sync([user("kx47", "suspended")])
        self.assertEqual(self.m.key_file("papaya"), f"{OTHER}\n")

    def test_check_reports_and_changes_nothing(self):
        self.m.add("kx47", key_text=f"{LAPTOP}\n")
        code, out = self.sync([user("kx47", "suspended")], check=True)
        self.assertEqual(code, 0)
        self.assertEqual(len(out), 2)
        self.assertEqual(self.m.key_file("kx47"), f"{LAPTOP}\n")
        self.assertEqual(self.m.usermods, [])

    def test_a_user_with_no_account_here_gets_the_key_file_and_the_run_fails(self):
        code, out = self.sync([user("nw11")])
        self.assertEqual(code, 1)
        self.assertEqual(self.m.key_file("nw11"), f"{LAPTOP}\n")
        self.assertIn("nw11: no account on this machine yet (./cluster apply --tags accounts makes it)", out)
        self.assertTrue(out[-1].startswith("FAILED: no account on this machine for nw11"))
        self.assertEqual(self.m.usermods, [])

    def test_in_a_preview_a_new_account_is_just_reported(self):
        code, out = self.sync([user("nw11")], check=True)
        self.assertEqual(code, 0, "apply makes the account before this runs; the preview only says so")
        self.assertEqual(len(out), 2)

    def test_a_change_that_doesnt_stick_fails_the_run(self):
        self.m.add("kx47", key_text=f"{LAPTOP}\n")
        self.m.run = lambda cmd, **kwargs: None              # a usermod that does nothing
        with self.assertRaises(cl.NotSettled):
            self.sync([user("kx47", "suspended")])

    def test_an_active_user_with_no_keys_is_an_error(self):
        self.m.add("kx47")
        with self.assertRaises(ValueError):
            self.sync([user("kx47", keys=[])])

    def test_the_file_is_written_whole_or_not_at_all(self):
        self.m.add("kx47", key_text=f"{LAPTOP}\n")
        self.sync([user("kx47", keys=[PHONE])])
        self.assertEqual([n for n in os.listdir(self.m.keys) if n.startswith(".")], [], "no temporary file left")

    def test_many_users_in_one_run(self):
        users = []
        for i in range(60):
            name = f"zz{i:02d}"
            self.m.add(name)
            users.append(user(name, keys=[f"ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI{i:02d}{'A' * 41} {name}@test"]))
        code, out = self.sync(users)
        self.assertEqual((code, len(out)), (0, 60))
        self.assertEqual(self.sync(users), (0, []))


if __name__ == "__main__":
    unittest.main()
