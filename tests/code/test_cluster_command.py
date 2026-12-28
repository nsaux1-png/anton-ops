"""Tests for the ./cluster command itself (logging, apply's flow, exit codes), in a sandbox copy of the repo.

Run:  ./cluster test --code
"""

import os
import unittest

from sandbox import ADMIN_KEY, KEY, Sandbox


class ClusterCommandTest(unittest.TestCase):
    def setUp(self):
        self.box = Sandbox()
        self.addCleanup(self.box.cleanup)

    def cluster(self, *args, **env):
        return self.box.cluster(*args, **env)

    def index_lines(self):
        with open(os.path.join(self.box.logs, "index.log")) as f:
            return f.read().splitlines()

    def only_log(self):
        logs = [n for n in os.listdir(self.box.logs) if n != "index.log"]
        self.assertEqual(len(logs), 1, logs)
        with open(os.path.join(self.box.logs, logs[0])) as f:
            return f.read()

    def test_run_is_logged_with_header_output_and_exit_code(self):
        r = self.cluster("ping")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        log = self.only_log()
        self.assertIn("== ./cluster ping", log)
        self.assertIn("operator=", log)
        self.assertIn("anton | SUCCESS", log)
        self.assertIn("== exit=0", log)
        [line] = self.index_lines()
        self.assertIn("\texit=0\t", line)
        self.assertIn("\tping\t", line)

    def test_log_is_not_readable_by_others(self):
        self.cluster("ping")
        name = [n for n in os.listdir(self.box.logs) if n != "index.log"][0]
        self.assertEqual(os.stat(os.path.join(self.box.logs, name)).st_mode & 0o007, 0)

    def test_failed_command_exits_1_and_index_says_so(self):
        r = self.cluster("ping", FAKE_EXIT="4")
        self.assertEqual(r.returncode, 1)
        self.assertIn("\texit=1\t", self.index_lines()[0])

    def test_apply_without_terminal_or_yes_is_refused_after_preview_only(self):
        r = self.cluster("apply")
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("REFUSED", r.stdout)
        calls = self.box.calls_made()
        self.assertEqual(len(calls), 1)
        self.assertIn("--check", calls[0])
        self.assertFalse(os.path.exists(self.box.state))

    def test_apply_yes_previews_applies_then_checks_settled(self):
        r = self.cluster("apply", "--yes")
        self.assertEqual(r.returncode, 0, r.stdout)
        calls = self.box.calls_made()
        self.assertEqual(len(calls), 3, calls)
        self.assertIn("--check", calls[0])
        self.assertNotIn("--check", calls[1])
        self.assertIn("--check", calls[2])
        self.assertIn("Done and settled.", r.stdout)

    def test_apply_with_nothing_to_change_stops_after_preview(self):
        open(self.box.state, "w").close()
        r = self.cluster("apply", "--yes")
        self.assertEqual(r.returncode, 0)
        self.assertIn("Nothing to change.", r.stdout)
        self.assertEqual(len(self.box.calls_made()), 1)

    def test_dry_run_changes_nothing(self):
        r = self.cluster("apply", "--dry-run")
        self.assertEqual(r.returncode, 0)
        self.assertEqual(len(self.box.calls_made()), 1)
        self.assertFalse(os.path.exists(self.box.state))

    def test_apply_refuses_uncommitted_changes(self):
        self.box.write("config/nodes.yml", "# changed\n")
        r = self.cluster("apply", "--yes")
        self.assertEqual(r.returncode, 2)
        self.assertIn("uncommitted", r.stdout)
        self.assertEqual(self.box.calls_made(), [])

    def test_apply_gives_out_ids_and_commits_them_first(self):
        self.box.git("rm", "-q", "config/uids.yml")              # a repo before its first apply
        self.box.git("commit", "-qm", "no IDs yet")
        r = self.cluster("apply", "--yes")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertTrue(self.box.commits()[0].startswith("Give out IDs: c0001=20000"), self.box.commits())
        self.assertIn("kx47: 10101", self.box.read("config/uids.yml"))
        self.assertEqual(self.box.git("status", "--porcelain"), "")

    def test_apply_refuses_a_broken_customers_file(self):
        self.box.write("config/customers.yml", self.box.read("config/customers.yml").replace("kx47", "kl47"))
        self.box.git("commit", "-qam", "break it")
        r = self.cluster("apply", "--yes")
        self.assertEqual(r.returncode, 2)
        self.assertIn("two letters (not i, l or o)", r.stdout)
        self.assertEqual(self.box.calls_made(), [])

    def test_apply_refuses_an_admin_key_that_is_a_customers(self):
        self.box.write("config/admins.yml", self.box.read("config/admins.yml").replace(ADMIN_KEY, KEY))
        self.box.git("commit", "-qam", "admin reuses kx47's key")
        r = self.cluster("apply", "--yes")
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("is also customer kx47's key", r.stdout)
        self.assertEqual(self.box.calls_made(), [])

    def test_apply_refuses_an_admin_with_no_keys(self):
        self.box.write("config/admins.yml", "admins:\n  papaya:\n    name: Test admin\n    keys: []\n")
        self.box.git("commit", "-qam", "no admin keys")
        r = self.cluster("apply", "--yes")
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("needs at least one key", r.stdout)
        self.assertEqual(self.box.calls_made(), [])

    def test_apply_refuses_an_admins_file_without_the_head_admin(self):
        self.box.write("config/admins.yml", self.box.read("config/admins.yml").replace("  papaya:", "  albert:"))
        self.box.git("commit", "-qam", "papaya renamed")
        r = self.cluster("apply", "--yes")
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("papaya must stay listed", r.stdout)
        self.assertEqual(self.box.calls_made(), [])

    def test_apply_refuses_unknown_customer_prices(self):
        text = self.box.read("config/customers.yml").replace("    name: Acme\n", "    name: Acme\n    rates:\n      gpu_hour.h100: 2.00\n")
        self.box.write("config/customers.yml", text)
        self.box.git("commit", "-qam", "bad price")
        r = self.cluster("apply", "--yes")
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("customer c4821: rates: no GPU model 'h100'", r.stdout)
        self.assertEqual(self.box.calls_made(), [])

    def test_apply_runs_from_a_frozen_copy_so_edits_during_the_run_dont_leak_in(self):
        self.box.write("ansible/site.yml", "# the committed playbook\n")
        self.box.git("commit", "-qam", "a playbook")
        r = self.cluster("apply", "--yes", FAKE_EDIT_REPO=self.box.root)
        self.assertEqual(r.returncode, 0, r.stdout)
        with open(self.box.calls + ".where") as f:
            where = [line.split() for line in f.read().splitlines()]
        self.assertEqual(len(where), 3)
        self.assertTrue(all(not w[0].startswith(self.box.root) for w in where), where)   # not the repo itself
        self.assertEqual(len({w[1] for w in where}), 1, "every pass saw the same, committed playbook")
        self.assertIn("# edited during the run", self.box.read("ansible/site.yml"))   # the edit did happen
        self.assertFalse(any(os.path.exists(w[0]) for w in where), "the copy is removed afterwards")
        self.assertIn("Running from a frozen copy of commit", r.stdout)

    def test_only_one_apply_at_a_time(self):
        import fcntl
        with open(os.path.join(self.box.logs, "apply.lock"), "a+") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            held.write("pid 1: ./cluster apply, by someone")
            held.flush()
            r = self.cluster("apply", "--yes")
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("Another ./cluster run is changing the machines (pid 1: ./cluster apply, by someone)", r.stdout)
        self.assertEqual(self.box.calls_made(), [])
        r = self.cluster("apply", "--yes")                      # free again once the other run has finished
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_runs_lists_the_index(self):
        self.cluster("ping")
        r = self.cluster("runs")
        self.assertEqual(r.returncode, 0)
        self.assertIn("ping", r.stdout)


if __name__ == "__main__":
    unittest.main()
