"""The quick sync's playbook (ansible/sync.yml, SOP-210): it runs the same task files as ./cluster apply, covers
every part of ./cluster apply that a change to an existing account needs, and stays quick. Whether it really
leaves the machines as a full apply would is tested on the cluster: tests/live/test_quick_sync.py."""

import glob
import os
import re
import subprocess
import unittest

import yaml

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
ANSIBLE = os.path.join(REPO, "ansible")

# Roles site.yml tags "accounts" (they read customers.yml) that the quick sync doesn't run, with the reason. A
# role added to the "accounts" tag must go in sync.yml or here.
NOT_IN_SYNC = {
    "admin_access": "admins' keys and sshd's settings; it also deletes key files of users who aren't active, which "
                    "customer_access/logins.yml does for customers itself",
}
# Tasks that read the customers outside the task files the quick sync runs, with the reason.
READ_OUTSIDE_SYNC = {
    ("admin_access", "No key files for anyone who isn't a current admin or an active customer user"):
        "keeps admins' and active customers' key files; cluster-customer-logins already removes inactive customers'",
}
# The parts of each role the quick sync runs, in order (site.yml runs the whole role).
IN_SYNC = [("accounts", "users"), ("customer_access", "logins"), ("customer_access", "sshd"),
           ("customer_storage", "folders"), ("customer_storage", "limits"), ("slurm_accounts", "main"),
           ("mail", "users"), ("billing", "config"), ("login_node", "user_limits"), ("scratch", "user_limits")]
# The commands the quick sync runs: each is one call for every customer or user, and checks its own work (or,
# for billing, is repeated hourly). A new one needs the same, and its own tests.
SYNC_COMMANDS = {"/usr/local/sbin/cluster-accounts", "/usr/local/sbin/cluster-customer-logins",
                 "/usr/local/sbin/cluster-customer-folders", "/usr/local/sbin/cluster-quota",
                 "/usr/local/sbin/cluster-slurm-accounts", "/usr/local/sbin/cluster-login-limits",
                 "/usr/local/sbin/cluster-scratch-limits",
                 "/usr/local/sbin/cluster-billing setup", "/usr/local/sbin/cluster-billing sync"}
READS_CUSTOMERS = re.compile(r"\baccounts(\.|\s*\|)")
TOOLS = ("accounts/files/cluster-accounts", "customer_access/files/cluster-customer-logins",
         "customer_storage/files/cluster-customer-folders", "customer_storage/files/cluster-quota",
         "slurm_accounts/files/cluster-slurm-accounts", "login_node/files/cluster-login-limits",
         "scratch/files/cluster-scratch-limits")


class Loader(yaml.SafeLoader):
    pass


Loader.add_constructor("!unsafe", lambda loader, node: loader.construct_scalar(node))


def load(path):
    with open(path) as f:
        return yaml.load(f, Loader=Loader)


def accounts_roles():
    """{role: tags} for the roles site.yml tags "accounts"."""
    found = {}
    for play in load(os.path.join(ANSIBLE, "site.yml")):
        for r in play.get("roles", []):
            if isinstance(r, dict):
                tags = [r["tags"]] if isinstance(r.get("tags"), str) else r.get("tags", [])
                if "accounts" in tags:
                    found[r["role"]] = tags
    return found


def sync_imports():
    """[(role, tasks_from)] that sync.yml imports, in order."""
    [play] = load(os.path.join(ANSIBLE, "sync.yml"))
    out = []
    for task in play["tasks"]:
        imp = task.get("ansible.builtin.import_role") or task.get("import_role")
        out.append((imp["name"], imp.get("tasks_from", "main")))
    return out


def tasks_of(role, name):
    return load(os.path.join(ANSIBLE, "roles", role, "tasks", f"{name}.yml")) or []


class SyncPlaybook(unittest.TestCase):
    def test_every_accounts_role_is_in_the_sync_or_says_why_not(self):
        roles = set(accounts_roles())
        self.assertTrue(roles)
        in_sync = {role for role, _ in sync_imports()}
        self.assertEqual(roles - in_sync - set(NOT_IN_SYNC), set(),
                         "a role reads customers.yml, but neither the quick sync runs it nor NOT_IN_SYNC says why not")
        self.assertEqual(in_sync - roles, set(), "the quick sync runs a role that ./cluster apply --tags accounts doesn't")
        self.assertEqual(in_sync & set(NOT_IN_SYNC), set())

    def test_every_task_that_reads_the_customers_is_in_the_sync(self):
        """So a new customer or user, or any change to one, needs nothing the quick sync doesn't do."""
        synced = set(sync_imports())
        found, in_sync = [], 0
        for path in sorted(glob.glob(os.path.join(ANSIBLE, "roles", "*", "tasks", "*.yml"))):
            role, name = path.split(os.sep)[-3], os.path.basename(path)[:-4]
            for task in load(path) or []:
                body = {k: v for k, v in task.items() if k != "name"}
                if not READS_CUSTOMERS.search(yaml.safe_dump(body)):
                    continue
                if (role, name) in synced:
                    in_sync += 1
                elif (role, task.get("name")) not in READ_OUTSIDE_SYNC:
                    found.append(f"{role}/{name}.yml: {task.get('name')}")
        self.assertEqual(found, [], "these read the customers but the quick sync doesn't run them")
        self.assertGreaterEqual(in_sync, 9, "the check sees the tasks it should (one per tool, sshd, the email list)")

    def test_it_imports_exactly_the_parts_listed(self):
        self.assertEqual(sync_imports(), IN_SYNC)

    def test_each_part_is_also_what_apply_runs(self):
        """A task file the sync runs is imported by its role's main.yml, so ./cluster apply runs the very same tasks."""
        for role, name in sync_imports():
            if name == "main":
                continue
            with self.subTest(role=role, part=name):
                imports = [t.get("ansible.builtin.import_tasks") or t.get("import_tasks") for t in tasks_of(role, "main")]
                self.assertIn(f"{name}.yml", imports)

    def test_the_customers_it_reads_are_worked_out_as_in_site_yml(self):
        [play] = load(os.path.join(ANSIBLE, "sync.yml"))
        site = load(os.path.join(ANSIBLE, "site.yml"))[0]
        mine = play["pre_tasks"][0]["ansible.builtin.set_fact"]["accounts"]
        theirs = [t for t in site["pre_tasks"] if "accounts" in t.get("ansible.builtin.set_fact", {})][0]
        self.assertEqual(mine, theirs["ansible.builtin.set_fact"]["accounts"])

    def test_it_stays_quick(self):
        [play] = load(os.path.join(ANSIBLE, "sync.yml"))
        self.assertIs(play["gather_facts"], False)
        self.assertEqual(play["strategy"], "free")

    def test_it_runs_only_the_known_self_checking_commands(self):
        found = set()
        for role, name in sync_imports():
            for task in tasks_of(role, name):
                cmd = task.get("ansible.builtin.command")
                if cmd is not None:
                    text = cmd["cmd"] if isinstance(cmd, dict) else cmd
                    found.add(re.sub(r"\{\{.*?\}\}", "", text).strip())
        self.assertEqual(found, SYNC_COMMANDS)

    def test_the_tools_verify_their_own_work(self):
        for path in TOOLS:
            with self.subTest(tool=path):
                with open(os.path.join(ANSIBLE, "roles", path)) as f:
                    self.assertIn("not settled", f.read())

    def test_both_playbooks_pass_ansibles_syntax_check(self):
        env = dict(os.environ, ANSIBLE_CONFIG=os.path.join(ANSIBLE, "ansible.cfg"), ANSIBLE_NOCOLOR="1")
        for playbook in ("sync.yml", "site.yml"):
            with self.subTest(playbook=playbook):
                r = subprocess.run(["ansible-playbook", "-i", os.path.join(REPO, "config", "nodes.yml"), playbook,
                                    "--syntax-check"], cwd=ANSIBLE, env=env, capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_no_role_takes_a_step_per_customer_or_user(self):
        """One command for everyone (the tools above), so no account command gets slower as accounts are added."""
        for path in sorted(glob.glob(os.path.join(ANSIBLE, "roles", "*", "tasks", "*.yml"))):
            for task in load(path) or []:
                with self.subTest(file=os.path.relpath(path, ANSIBLE), task=task.get("name")):
                    self.assertNotRegex(str(task.get("loop", "")), r"accounts(\.|\s*\|)")
                    self.assertNotIn("with_items", task)

    def test_the_users_module_isnt_used_for_customers(self):
        """cluster-accounts makes and keeps customers' users; cluster-customer-logins their shell and expiry."""
        for path in sorted(glob.glob(os.path.join(ANSIBLE, "roles", "*", "tasks", "*.yml"))):
            for task in load(path) or []:
                with self.subTest(file=os.path.relpath(path, ANSIBLE), task=task.get("name")):
                    self.assertNotIn("accounts", str(task.get("ansible.builtin.user", "")))
                    self.assertNotIn("accounts", str(task.get("ansible.builtin.group", "")))

if __name__ == "__main__":
    unittest.main()
