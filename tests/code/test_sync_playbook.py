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

# Roles site.yml tags "accounts" (they read customers.yml) whose work only a new customer or user needs, so the
# quick sync leaves them to ./cluster apply --tags accounts (user add and customer add run it). A role added to
# the "accounts" tag must go in sync.yml or here, with the reason.
NEW_ACCOUNTS_ONLY = {
    "accounts": "Linux users and groups with fixed IDs, and no sub-ID ranges: made once per new account "
                "(their login shell and expiry are cluster-customer-logins', in customer_access/logins.yml)",
    "admin_access": "admins' keys and sshd's settings; it deletes key files of users who aren't active, and "
                    "customer_access/logins.yml does that for customers itself",
    "login_node": "each user's limits on the login node, by UID: the same for every user, set when they're made",
}
# Parts of a role in both: site.yml runs the whole role, sync.yml only this task file.
IN_SYNC = {"customer_access": "logins", "slurm_accounts": "main", "mail": "users", "customer_storage": "limits",
           "billing": "config", "scratch": "user_limits"}
# The commands the quick sync runs: each is one call for every customer or user, and checks its own work (or,
# for billing, is repeated hourly). A new one needs the same, and its own tests.
SYNC_COMMANDS = {"/usr/local/sbin/cluster-customer-logins", "/usr/local/sbin/cluster-slurm-accounts",
                 "/usr/local/sbin/cluster-quota", "/usr/local/sbin/cluster-scratch-limits",
                 "/usr/local/sbin/cluster-billing setup", "/usr/local/sbin/cluster-billing sync"}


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
    def test_every_accounts_role_is_in_the_sync_or_listed_as_new_accounts_only(self):
        roles = set(accounts_roles())
        self.assertTrue(roles)
        in_sync = {role for role, _ in sync_imports()}
        self.assertEqual(roles - in_sync - set(NEW_ACCOUNTS_ONLY), set(),
                         "a role reads customers.yml, but neither the quick sync runs it nor NEW_ACCOUNTS_ONLY says why not")
        self.assertEqual(in_sync - roles, set(), "the quick sync runs a role that ./cluster apply --tags accounts doesn't")
        self.assertEqual(in_sync & set(NEW_ACCOUNTS_ONLY), set())

    def test_it_imports_exactly_the_parts_listed(self):
        self.assertEqual(dict(sync_imports()), IN_SYNC)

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
        for role, name in sync_imports():
            for task in tasks_of(role, name):
                with self.subTest(role=role, task=task.get("name")):
                    loop = str(task.get("loop", ""))
                    self.assertNotRegex(loop, r"accounts\.(users|customers)", "one command for everyone, not a step each")

    def test_it_runs_only_the_known_self_checking_commands(self):
        found = set()
        for role, name in sync_imports():
            for task in tasks_of(role, name):
                cmd = task.get("ansible.builtin.command")
                if cmd is not None:
                    text = cmd["cmd"] if isinstance(cmd, dict) else cmd
                    found.add(re.sub(r"\{\{.*?\}\}", "", text).strip())
        self.assertEqual(found, SYNC_COMMANDS)

    def test_the_new_tools_verify_their_own_work(self):
        for path in ("customer_access/files/cluster-customer-logins", "scratch/files/cluster-scratch-limits",
                     "slurm_accounts/files/cluster-slurm-accounts", "customer_storage/files/cluster-quota"):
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

    def test_the_old_per_user_steps_are_gone_from_the_roles(self):
        """Key files, shells and expiry, and /scratch limits each have one place now (the tools above)."""
        for role, name in (("customer_access", "main"), ("scratch", "main"), ("accounts", "main")):
            for task in tasks_of(role, name):
                with self.subTest(role=role, task=task.get("name")):
                    self.assertNotIn("cluster_scratch_limits", str(task.get("loop", "")))
                    user = task.get("ansible.builtin.user") or {}
                    self.assertNotIn("shell", user)
                    self.assertNotIn("expires", user)
                    copy = task.get("ansible.builtin.copy") or {}
                    self.assertNotIn("/etc/ssh/authorized_keys/{{ item", str(copy.get("dest", "")))


if __name__ == "__main__":
    unittest.main()
