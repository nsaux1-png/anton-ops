"""Tests for cluster-accounts (SOP-141): customers' groups and users with fixed IDs and no sub-ID ranges, run by
./cluster apply and the quick sync. passwd, group, shadow and the sub-ID files are stand-ins; groupadd, useradd
and usermod edit them, so nothing here touches the real machine."""

import importlib.machinery
import importlib.util
import io
import json
import os
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
PATH = os.path.join(REPO, "ansible/roles/accounts/files/cluster-accounts")
loader = importlib.machinery.SourceFileLoader("cluster_accounts_tool", PATH)
spec = importlib.util.spec_from_loader(loader.name, loader)
ca = importlib.util.module_from_spec(spec)
loader.exec_module(ca)

WANT = {"customers": [{"code": "c0001", "gid": 20000}, {"code": "c4821", "gid": 20001}],
        "users": [{"name": "zz01", "uid": 10100, "customer": "c0001"},
                  {"name": "kx47", "uid": 10101, "customer": "c4821"}]}


class FakeMachine:
    def __init__(self):
        self.groups = {"wheel": {"gid": 10, "members": ["papaya"]}, "papaya": {"gid": 1000, "members": []}}
        self.users = {"papaya": {"uid": 1000, "gid": 1000, "gecos": "Admin", "home": "/home/papaya", "password": "$6$x"}}
        self.subids = {"/etc/subuid": ["papaya:100000:65536\n"], "/etc/subgid": ["papaya:100000:65536\n"]}
        self.commands = []

    def settle(self):
        """As apply left things: both groups and users, right."""
        for c in WANT["customers"]:
            self.groups[c["code"]] = {"gid": c["gid"], "members": []}
        for u in WANT["users"]:
            self.users[u["name"]] = {"uid": u["uid"], "gid": self.groups[u["customer"]]["gid"], "gecos": "",
                                     "home": f"/cluster/home/{u['name']}", "password": "!!"}
        return self

    def read(self):
        return {"groups": {k: dict(v, members=list(v["members"])) for k, v in self.groups.items()},
                "users": {k: dict(v) for k, v in self.users.items()},
                "subids": {k: list(v) for k, v in self.subids.items()}}

    def run(self, cmd, **kwargs):
        self.commands.append(cmd)
        if cmd[0] == "groupadd":
            self.groups[cmd[-1]] = {"gid": int(cmd[2]), "members": []}
        elif cmd[0] == "useradd":
            opts, args, i = cmd[1:-1], {}, 0
            while i < len(opts):
                if opts[i] == "-M":
                    i += 1
                    continue
                args.setdefault(opts[i], opts[i + 1])
                i += 2
            self.users[cmd[-1]] = {"uid": int(args["-u"]), "gid": self.groups[args["-g"]]["gid"], "gecos": args["-c"],
                                   "home": args["-d"], "password": args["-p"], "shell": args["-s"],
                                   "expire": args["-e"]}
        elif cmd[0] == "usermod":
            name, opts = cmd[-1], cmd[1:-1]
            u = self.users[name]
            for flag, value in zip(opts[::2], opts[1::2]):
                if flag == "-g":
                    u["gid"] = self.groups[value]["gid"]
                elif flag == "-d":
                    u["home"] = value
                elif flag == "-c":
                    u["gecos"] = value
                elif flag == "-p":
                    u["password"] = value
                elif flag == "-G":
                    for g in self.groups.values():
                        if name in g["members"]:
                            g["members"].remove(name)
        else:
            raise AssertionError(cmd)

    def write(self, path, lines):
        self.subids[path] = list(lines)


def sync(machine, want=WANT, check=False):
    out = []
    code = ca.main(["--check"] if check else [], io.StringIO(json.dumps(want)), machine.read, machine.run,
                   machine.write, out.append)
    return code, out


class Accounts(unittest.TestCase):
    def test_settled_means_silent(self):
        m = FakeMachine().settle()
        self.assertEqual(sync(m), (0, []))
        self.assertEqual(m.commands, [])

    def test_a_new_customer_and_user_are_made_locked_with_their_ids(self):
        m = FakeMachine()
        code, out = sync(m)
        self.assertEqual(code, 0, out)
        self.assertEqual(out[:2], ["group c0001 (GID 20000) added", "group c4821 (GID 20001) added"])
        self.assertEqual(m.groups["c4821"]["gid"], 20001)
        kx = m.users["kx47"]
        self.assertEqual((kx["uid"], kx["gid"], kx["home"], kx["gecos"], kx["password"]),
                         (10101, 20001, "/cluster/home/kx47", "", "!!"))
        self.assertEqual((kx["shell"], kx["expire"]), ("/sbin/nologin", "1970-01-02"),
                         "locked until cluster-customer-logins opens it")
        useradd = [c for c in m.commands if c[0] == "useradd"][0]
        self.assertIn("-M", useradd, "the home folder is made on the storage, by cluster-customer-folders")
        self.assertIn("SUB_UID_COUNT=0", useradd)
        self.assertIn("SUB_GID_COUNT=0", useradd)
        self.assertEqual(sync(m), (0, []), "and then it's settled")

    def test_groups_come_before_their_users(self):
        m = FakeMachine()
        sync(m)
        kinds = [c[0] for c in m.commands]
        self.assertLess(max(i for i, k in enumerate(kinds) if k == "groupadd"), kinds.index("useradd"))

    def test_drift_is_put_right(self):
        m = FakeMachine().settle()
        m.users["kx47"].update(gecos="Alice Chen", home="/home/kx47", password="$6$secret")
        m.groups["wheel"]["members"].append("kx47")
        code, out = sync(m)
        self.assertEqual(code, 0)
        self.assertEqual(out, ["user kx47: home -> /cluster/home/kx47, no real name, no password, not in wheel"])
        self.assertEqual((m.users["kx47"]["gecos"], m.users["kx47"]["password"]), ("", "!!"))
        self.assertNotIn("kx47", m.groups["wheel"]["members"])
        self.assertEqual(m.groups["wheel"]["members"], ["papaya"], "only the customer is taken out")

    def test_a_user_in_the_wrong_group_is_moved(self):
        m = FakeMachine().settle()
        m.users["kx47"]["gid"] = 20000
        self.assertEqual(sync(m)[1], ["user kx47: group -> c4821"])
        self.assertEqual(m.users["kx47"]["gid"], 20001)

    def test_sub_id_ranges_are_taken_away_from_customers_only(self):
        m = FakeMachine().settle()
        m.subids["/etc/subuid"].append("kx47:165536:65536\n")
        m.subids["/etc/subgid"].append("kx47:165536:65536\n")
        code, out = sync(m)
        self.assertEqual(out, ["/etc/subuid: no ranges for kx47", "/etc/subgid: no ranges for kx47"])
        self.assertEqual(m.subids["/etc/subuid"], ["papaya:100000:65536\n"])

    def test_a_different_id_is_never_changed_and_fails_the_run(self):
        for what, change in (("user", lambda m: m.users["kx47"].update(uid=10555)),
                             ("group", lambda m: m.groups["c4821"].update(gid=20555))):
            with self.subTest(what=what):
                m = FakeMachine().settle()
                change(m)
                code, out = sync(m)
                self.assertEqual(code, 1)
                self.assertIn("fix by hand", out[-1])
                self.assertFalse([c for c in m.commands if c[0] == "usermod" and "-u" in c])

    def test_an_id_someone_else_has_fails_the_run(self):
        m = FakeMachine()
        m.users["intruder"] = {"uid": 10101, "gid": 1000, "gecos": "", "home": "/x", "password": "!!"}
        m.groups["other"] = {"gid": 20000, "members": []}
        code, out = sync(m)
        self.assertEqual(code, 1)
        self.assertIn("group c0001: GID 20000 already belongs to group other here", out)
        self.assertIn("user kx47: UID 10101 already belongs to intruder here", out)
        self.assertIn("user zz01: skipped, its group c0001 isn't right here", out)
        self.assertNotIn("kx47", m.users)
        self.assertNotIn("zz01", m.users)

    def test_check_reports_and_changes_nothing(self):
        m = FakeMachine()
        code, out = sync(m, check=True)
        self.assertEqual(code, 0)
        self.assertEqual(len(out), 4)
        self.assertEqual(m.commands, [])

    def test_admins_and_others_are_left_alone(self):
        m = FakeMachine()
        sync(m)
        self.assertEqual(m.users["papaya"]["gecos"], "Admin")
        self.assertEqual(m.groups["wheel"]["members"], ["papaya"])

    def test_a_change_that_doesnt_stick_fails_the_run(self):
        m = FakeMachine().settle()
        m.users["kx47"]["gecos"] = "Alice"
        m.run = lambda cmd, **kw: None
        with self.assertRaises(ca.NotSettled):
            sync(m)


if __name__ == "__main__":
    unittest.main()
