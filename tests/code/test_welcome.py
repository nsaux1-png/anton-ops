"""Tests for clusterlib.welcome: the "send us your key" message and the welcome message (SOP-210).

They must match the real setup: the login address and port in config/nodes.yml, the folders the accounts
role makes, the guide's real path, the commands customers really have, and an ~/.ssh/config entry that
ssh itself reads the way we mean.
"""

import os
import subprocess
import sys
import tempfile
import unittest

import yaml

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
sys.path.insert(0, REPO)

from clusterlib import config as cfg, welcome   # noqa: E402

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOlIa7dt5DISYUNqy1KetIR7aipepSVvgF5WjS1QB/5c alice@laptop"
PHONE = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIN5OhRbbsluoyujaa+cdoW7P4tZqqQnYfh4oOtJHdD5p alice phone"
CONFIG = {
    "defaults": {"storage_gb": 150, "max_gpus": 4},
    "customers": {
        "c4821": {"name": "Acme Robotics", "users": {
            "kx47": {"name": "Alice", "email": "a@acme.example", "ssh_keys": [KEY, PHONE], "role": "manager"}}},
        "c5000": {"name": "Big Co", "storage_gb": 900, "users": {
            "bt82": {"name": "Bob", "email": "b@big.example", "ssh_keys": [KEY.replace("Ol", "Om")]}}},
    },
}
SITE = {"host": "47.36.77.48", "port": 52200, "support": "help@example.com"}


def nodes_file(**vars_):
    f = tempfile.NamedTemporaryFile("w", suffix=".yml", delete=False)
    yaml.safe_dump({"all": {"vars": vars_}}, f)
    f.close()
    return f.name


class Site(unittest.TestCase):
    def test_the_real_nodes_file_gives_the_public_address_port_and_support(self):
        with open(welcome.NODES_FILE) as f:
            v = yaml.safe_load(f)["all"]["vars"]
        s = welcome.site()
        self.assertEqual(s["host"], v.get("login_name") or v["public_ssh_address"])
        self.assertEqual(s["port"], v["public_ssh_port"])
        self.assertIn("@", s["support"])

    def test_a_dns_name_wins_over_the_address(self):
        path = nodes_file(public_ssh_address="47.36.77.48", public_ssh_port=52200, support_email="x@y.example",
                          login_name="login.example.com")
        self.addCleanup(os.unlink, path)
        self.assertEqual(welcome.site(path)["host"], "login.example.com")

    def test_missing_settings_are_an_error_not_a_blank(self):
        path = nodes_file(public_ssh_address="47.36.77.48", public_ssh_port=52200)
        self.addCleanup(os.unlink, path)
        with self.assertRaisesRegex(welcome.WelcomeError, "support_email"):
            welcome.site(path)


class AccessRequest(unittest.TestCase):
    def test_says_how_to_make_a_key_on_each_system_and_what_not_to_send(self):
        text = welcome.access_request_text(SITE)
        self.assertIn("ssh-keygen -t ed25519", text)
        self.assertIn("cat ~/.ssh/id_ed25519.pub", text)
        self.assertIn("type $env:USERPROFILE\\.ssh\\id_ed25519.pub", text)
        self.assertIn("Never send the file WITHOUT .pub", text)
        self.assertIn("Overwrite (y/n)?", text)
        self.assertIn("help@example.com", text)


class Welcome(unittest.TestCase):
    def text(self, user="kx47", site=SITE):
        return welcome.welcome_text(site, user, CONFIG)

    def test_username_login_command_and_folders(self):
        text = self.text()
        self.assertIn("Username:   kx47", text)
        self.assertIn("ssh -p 52200 kx47@47.36.77.48", text)
        self.assertIn("/cluster/home/kx47", text)
        self.assertIn("/cluster/projects/c4821", text)
        self.assertIn("any of your 2 keys works", text)
        self.assertIn("help@example.com", text)

    def test_storage_limit_is_the_customers_own_or_the_default(self):
        self.assertIn("storage limit is 150 GiB", self.text("kx47"))
        self.assertIn("storage limit is 900 GiB", self.text("bt82"))

    def test_says_nothing_is_backed_up(self):
        self.assertIn("Nothing is backed up", self.text())

    def test_managers_are_told_about_the_statement_and_others_arent(self):
        self.assertIn("as a manager", self.text("kx47"))
        self.assertNotIn("as a manager", self.text("bt82"))

    def test_port_22_needs_no_option(self):
        self.assertIn("ssh kx47@login.example.com", self.text(site=dict(SITE, host="login.example.com", port=22)))

    def test_unknown_user(self):
        with self.assertRaises(welcome.WelcomeError):
            self.text("nobody")

    def test_the_ssh_config_entry_means_what_we_say(self):
        # Cut the entry out of the message and let ssh itself read it.
        lines = self.text().splitlines()
        start = lines.index("    Host cluster")
        entry = [line[4:] for line in lines[start:start + 6]]
        with tempfile.NamedTemporaryFile("w") as f:
            f.write("\n".join(entry) + "\n")
            f.flush()
            out = subprocess.run(["ssh", "-G", "-F", f.name, "cluster"], capture_output=True, text=True).stdout
        got = dict(line.split(" ", 1) for line in out.splitlines() if " " in line)
        self.assertEqual(got["hostname"], "47.36.77.48")
        self.assertEqual(got["port"], "52200")
        self.assertEqual(got["user"], "kx47")
        self.assertEqual(got["identitiesonly"], "yes")

    def test_the_guide_path_is_where_the_guide_is_put(self):
        with open(os.path.join(REPO, "ansible", "roles", "user_environment", "tasks", "main.yml")) as f:
            tasks = yaml.safe_load(f)
        dests = []
        for task in tasks:
            if "ansible.builtin.copy" in task:
                dest = task["ansible.builtin.copy"]["dest"]
                dests += [dest.replace("{{ item.dest }}", i["dest"]) for i in task.get("loop", [])] or [dest]
        self.assertIn(welcome.GUIDE, dests)
        self.assertIn("/cluster/docs/AGENTS.md", dests)

    def test_the_customers_guide_gives_the_same_address_port_and_contact(self):
        # The guide is written by hand; this keeps it from drifting from config/nodes.yml.
        s = welcome.site()
        with open(os.path.join(REPO, "docs", "user-guide.md")) as f:
            guide = f.read()
        self.assertIn(welcome.ssh_command(s, "kx47"), guide)
        self.assertIn(f"HostName {s['host']}", guide)
        self.assertIn(f"Port {s['port']}", guide)
        self.assertIn(s["support"], guide)
        self.assertNotIn("<login address>", guide)

    def test_the_agents_guide_matches_the_real_setup(self):
        with open(os.path.join(REPO, "docs", "agents-guide.md")) as f:
            agents = f.read()
        with open(os.path.join(REPO, "ansible", "roles", "slurm_common", "defaults", "main.yml")) as f:
            slurm = yaml.safe_load(f)
        with open(os.path.join(REPO, "config", "rates.yml")) as f:
            rates = yaml.safe_load(f)
        with open(welcome.NODES_FILE) as f:
            node = yaml.safe_load(f)["all"]["children"]["compute"]["children"]["gpu_nodes"]["hosts"]["douglas1"]
        for p in slurm["slurm_partitions"]:
            self.assertRegex(agents, rf"`{p['name']}` \| {rates['tiers'][p['name']]}×", p["name"])
        self.assertIn(f"about {node['scratch_gib_per_gpu']} GiB per GPU", agents)
        self.assertIn(welcome.site()["support"], agents)
        self.assertIn(welcome.GUIDE, agents)
        self.assertIn("/cluster/docs/AGENTS.md", open(os.path.join(REPO, "ansible", "roles", "user_environment",
                                                                   "templates", "welcome.j2")).read())

    def test_the_commands_it_names_are_customers_commands(self):
        with open(os.path.join(REPO, "ansible", "roles", "billing", "tasks", "main.yml")) as f:
            text = f.read()
        self.assertIn("command: credits", text)

    def test_the_folders_are_the_ones_the_accounts_get(self):
        spec = cfg.quota_spec({"customers": [{"code": "c4821", "gid": 20001, "storage_gb": 150}],
                               "users": [{"name": "kx47", "customer": "c4821", "uid": 10101, "gid": 20001,
                                          "status": "active"}]})
        text = repr(spec)
        self.assertIn("home/kx47", text)
        self.assertIn("projects/c4821", text)


if __name__ == "__main__":
    unittest.main()
