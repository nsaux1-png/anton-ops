"""The quick sync from ./cluster's side (SOP-210), in a sandbox copy of the repo: which commands take it, that it
runs ansible/sync.yml once from a frozen copy of the commit (no preview, no second check, no code tests), what
it refuses, and --test-customers-file, which the live tests use. What it does on the machines is tested by
tests/live/test_quick_sync.py; the tools it runs by test_customer_logins.py, test_scratch_limits.py and
test_slurm_accounts.py; the playbook's shape by test_sync_playbook.py."""

import fcntl
import os
import unittest

import yaml

from sandbox import KEY, NEW_KEY, PHONE_KEY, Sandbox

# Every way an admin changes an existing account, with a valid value for each field.
USER_FIELDS = {"name": "Alice Smith", "email": "alice@new.example", "role": "manager", "discount_percent": "10",
               "max_gpus": "2", "max_queued_jobs": "40", "max_running_jobs": "3", "max_job_days": "2"}
CUSTOMER_FIELDS = {"name": "Acme Two", "billing_email": "bills@acme.example", "storage_gb": "300",
                   "discount_percent": "5", "max_gpus": "3", "max_queued_jobs": "60", "max_running_jobs": "none",
                   "max_job_days": "3", "company_max_gpus": "6", "company_max_queued_jobs": "900",
                   "company_max_running_jobs": "8"}


class QuickChanges(unittest.TestCase):
    def setUp(self):
        self.box = Sandbox()
        self.addCleanup(self.box.cleanup)

    def cluster(self, *args, **env):
        return self.box.cluster(*args, **env)

    def assertQuick(self, r, calls_before=0):
        """One ansible-playbook run of sync.yml, for real (not a check), from a frozen copy, not the repo."""
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        calls = self.box.calls_made()[calls_before:]
        self.assertEqual(len(calls), 1, calls)
        self.assertRegex(calls[0], r"^ansible-playbook -i \S*/cluster-run-[^/]+/config/nodes\.yml sync\.yml --diff$")
        with open(self.box.calls + ".where") as f:
            where = f.read().splitlines()[-1].split()[0]
        self.assertNotEqual(os.path.realpath(where), os.path.realpath(os.path.join(self.box.root, "ansible")))
        self.assertIn("the machines match commit", r.stdout)
        self.assertNotIn("Done and settled", r.stdout)
        self.assertNotIn("-- Preview", r.stdout)

    def test_every_user_field_takes_the_quick_sync(self):
        for field, value in USER_FIELDS.items():
            with self.subTest(field=field):
                before = len(self.box.calls_made())
                r = self.cluster("user", "set", "kx47", field, value, "--yes")
                self.assertQuick(r, before)
                self.assertEqual(self.box.commits()[0], f"Set kx47 {field}")

    def test_every_customer_field_takes_the_quick_sync(self):
        for field, value in CUSTOMER_FIELDS.items():
            with self.subTest(field=field):
                before = len(self.box.calls_made())
                self.assertQuick(self.cluster("customer", "set", "c4821", field, value, "--yes"), before)
                self.assertEqual(self.box.commits()[0], f"Set c4821 {field}")

    def test_keys_and_suspend_resume_remove_take_the_quick_sync(self):
        steps = [("user", "key", "add", "kx47", "--key", PHONE_KEY), ("user", "key", "remove", "kx47", "phone"),
                 ("user", "suspend", "kx47"), ("user", "resume", "kx47"), ("user", "remove", "kx47")]
        for step in steps:
            with self.subTest(step=" ".join(step[:3])):
                before = len(self.box.calls_made())
                self.assertQuick(self.cluster(*step, "--yes"), before)
        customers = yaml.safe_load(self.box.read("config/customers.yml"))["customers"]
        self.assertEqual(customers["c4821"]["users"]["kx47"]["status"], "removed")
        self.assertEqual(customers["c4821"]["users"]["kx47"]["ssh_keys"], [KEY])

    def test_the_quick_sync_gets_the_committed_change(self):
        self.assertQuick(self.cluster("user", "set", "kx47", "max_gpus", "9", "--yes"))
        with open(self.box.calls + ".customers") as f:
            given = yaml.safe_load(f)
        self.assertEqual(given["customers"]["c4821"]["users"]["kx47"]["max_gpus"], 9)
        self.assertEqual(self.box.git("status", "--porcelain"), "")

    def test_no_code_tests_on_the_quick_path(self):
        # Without CLUSTER_SKIP_CODE_TESTS a full apply runs the code tests (the sandbox has none, so it would fail).
        r = self.cluster("user", "set", "kx47", "max_gpus", "5", "--yes", CLUSTER_SKIP_CODE_TESTS="")
        self.assertQuick(r)
        self.assertNotIn("-- code tests", r.stdout)
        full = self.cluster("user", "set", "kx47", "max_gpus", "6", "--yes", "--full", CLUSTER_SKIP_CODE_TESTS="")
        self.assertIn("-- code tests", full.stdout)

    def test_new_customers_and_users_take_the_quick_sync_with_their_ids_committed_first(self):
        r = self.cluster("customer", "add", "--name", "New Co", "--yes")
        self.assertQuick(r)
        code = [c for c in yaml.safe_load(self.box.read("config/customers.yml"))["customers"] if c not in ("c0001", "c4821")][0]
        self.assertEqual(self.box.commits()[:2], [f"Give out IDs: {code}=20002", f"Add customer {code}"])
        with open(self.box.calls + ".customers") as f:
            self.assertIn(code, yaml.safe_load(f)["customers"], "the sync got the new customer")
        before = len(self.box.calls_made())
        r = self.cluster("user", "add", code, "--name", "First", "--email", "f@new.example", "--key", NEW_KEY, "--yes")
        self.assertQuick(r, before)
        self.assertTrue(self.box.commits()[0].startswith("Give out IDs: "), self.box.commits()[:2])
        self.assertIn("Send this to f@new.example", r.stdout, "the welcome message, after the sync")
        # A test customer's user: its key is made before the sync (the sandbox's own key folder, never /etc).
        r = self.cluster("customer", "add", "--test", "--name", "Test 2", "--yes")
        self.assertEqual(r.returncode, 0, r.stdout)
        r = self.cluster("user", "add", "c0002", "--name", "T2", "--email", "t2@localhost", "--yes")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertTrue(os.path.exists(os.path.join(self.box.test_keys, "zz02.pub")))
        self.assertLess(r.stdout.index("Making an SSH key for test user zz02"), r.stdout.index("-- Quick sync"))

    def test_full_still_applies_everything(self):
        r = self.cluster("user", "set", "kx47", "max_gpus", "5", "--yes", "--full")
        self.assertEqual(r.returncode, 0, r.stdout)
        calls = self.box.calls_made()
        self.assertEqual(len(calls), 3, calls)
        self.assertTrue(all("site.yml" in c and "--tags" not in c and "sync.yml" not in c for c in calls), calls)

    def test_a_dry_run_changes_nothing_and_runs_nothing(self):
        before = self.box.commits()
        r = self.cluster("user", "set", "kx47", "max_gpus", "5", "--dry-run")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("+        max_gpus: 5", r.stdout)
        self.assertEqual(self.box.commits(), before)
        self.assertEqual(self.box.calls_made(), [])

    def test_a_failed_sync_says_so_and_keeps_the_commit(self):
        r = self.cluster("user", "set", "kx47", "max_gpus", "5", "--yes", FAKE_PLAYBOOK_EXIT="2")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("The quick sync FAILED", r.stdout)
        self.assertIn("./cluster sync", r.stdout)
        self.assertEqual(self.box.commits()[0], "Set kx47 max_gpus", "the repo still says what's wanted")
        self.assertEqual(self.box.git("status", "--porcelain"), "")

    def test_an_account_without_ids_gets_them_first(self):
        # An earlier add that never finished: kx47 is in customers.yml but has no IDs yet. The quick sync makes it.
        self.box.write("config/uids.yml", "groups:\n  c0001: 20000\n  c4821: 20001\nusers:\n  zz01: 10100\n")
        self.box.git("commit", "-qam", "kx47 not made yet")
        r = self.cluster("user", "set", "kx47", "max_gpus", "5", "--yes")
        self.assertQuick(r)
        self.assertEqual(self.box.commits()[:2], ["Give out IDs: kx47=10101", "Set kx47 max_gpus"])
        self.assertIn("kx47: 10101", self.box.read("config/uids.yml"))

    def test_another_run_changing_the_machines_blocks_it(self):
        with open(os.path.join(self.box.logs, "apply.lock"), "a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            before = self.box.commits()
            r = self.cluster("user", "set", "kx47", "max_gpus", "5", "--yes")
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("Another ./cluster run", r.stdout)
        self.assertEqual(self.box.commits(), before)
        self.assertEqual(self.box.calls_made(), [])

    def test_uncommitted_changes_block_it(self):
        self.box.write("config/customers.yml", self.box.read("config/customers.yml") + "# hand edit\n")
        r = self.cluster("user", "set", "kx47", "max_gpus", "5", "--yes")
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertEqual(self.box.calls_made(), [])


class SyncCommand(unittest.TestCase):
    def setUp(self):
        self.box = Sandbox()
        self.addCleanup(self.box.cleanup)

    def cluster(self, *args, **env):
        return self.box.cluster(*args, **env)

    def test_it_runs_the_quick_sync_once(self):
        r = self.cluster("sync", "--yes")
        self.assertEqual(r.returncode, 0, r.stdout)
        calls = self.box.calls_made()
        self.assertEqual(len(calls), 1, calls)
        self.assertTrue(calls[0].endswith("sync.yml --diff"), calls)
        self.assertRegex(r.stdout, r"Done in \d+ s: the machines match commit [0-9a-f]+ \(1 change\)")

    def test_it_asks_first(self):
        r = self.cluster("sync")
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("pass --yes", r.stdout)
        self.assertEqual(self.box.calls_made(), [])

    def test_a_dry_run_is_a_check_run(self):
        r = self.cluster("sync", "--dry-run")
        self.assertEqual(r.returncode, 0, r.stdout)
        calls = self.box.calls_made()
        self.assertEqual(len(calls), 1, calls)
        self.assertTrue(calls[0].endswith("sync.yml --check --diff"), calls)
        self.assertIn("Dry run: the 1 change(s) above were not made.", r.stdout)

    def test_a_hand_edit_must_be_committed_first(self):
        self.box.write("config/rates.yml", self.box.read("config/rates.yml") + "# hand edit\n")
        r = self.cluster("sync", "--yes")
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("uncommitted", r.stdout)
        self.assertEqual(self.box.calls_made(), [])

    def test_a_customer_added_by_hand_gets_its_ids_committed_then_synced(self):
        text = self.box.read("config/customers.yml").replace("customers:\n", "customers:\n  c5555:\n    name: Hand Co\n", 1)
        self.box.write("config/customers.yml", text)
        self.box.git("commit", "-qam", "a customer added by hand")
        r = self.cluster("sync", "--yes")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(self.box.commits()[0], "Give out IDs: c5555=20002")
        self.assertEqual(len(self.box.calls_made()), 1)
        self.assertEqual(self.box.git("status", "--porcelain"), "")

    def test_bad_prices_are_refused_before_anything_runs(self):
        text = self.box.read("config/customers.yml").replace("    name: Acme\n", "    name: Acme\n    discount_percent: 100\n")
        self.box.write("config/customers.yml", text)
        self.box.git("commit", "-qam", "free for Acme")
        r = self.cluster("sync", "--yes")
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertEqual(self.box.calls_made(), [])


class TestCustomersFile(unittest.TestCase):
    """--test-customers-file: the live tests change test users on the machines without a commit."""

    def setUp(self):
        self.box = Sandbox()
        self.addCleanup(self.box.cleanup)
        self.path = os.path.join(self.box.test_key_file + ".customers.yml")

    def given(self):
        with open(self.box.calls + ".customers") as f:
            return yaml.safe_load(f)

    def write(self, edit):
        text = edit(self.box.read("config/customers.yml"))
        with open(self.path, "w") as f:
            f.write(text)
        return self.path

    def test_a_test_users_settings_go_to_the_machines_without_a_commit(self):
        path = self.write(lambda t: t.replace("        email: t@localhost\n",
                                              "        email: t@localhost\n        max_gpus: 1\n        status: suspended\n"))
        before = self.box.commits()
        r = self.box.cluster("sync", "--yes", "--test-customers-file", path)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(self.given()["customers"]["c0001"]["users"]["zz01"]["max_gpus"], 1)
        self.assertEqual(self.given()["customers"]["c0001"]["users"]["zz01"]["status"], "suspended")
        self.assertIn("-- Test run: customers.yml from", r.stdout)
        self.assertIn("+        status: suspended", r.stdout)
        self.assertEqual(self.box.commits(), before)
        self.assertEqual(self.box.git("status", "--porcelain"), "")

    def test_anything_but_test_customers_is_refused(self):
        cases = {
            "a real customer": lambda t: t.replace("    name: Acme\n", "    name: Acme\n    storage_gb: 9\n"),
            "a real user": lambda t: t.replace("        email: alice@acme.example\n",
                                               "        email: alice@acme.example\n        max_gpus: 1\n"),
            "the defaults": lambda t: t.replace("  max_gpus: 4\n", "  max_gpus: 5\n"),
            "a new test user": lambda t: t.replace("  c4821:\n", f"""      zz09:
        name: Extra
        email: x@localhost
        ssh_key_file: {self.box.test_key_file}
  c4821:
"""),
        }
        for what, edit in cases.items():
            with self.subTest(what=what):
                r = self.box.cluster("sync", "--yes", "--test-customers-file", self.write(edit))
                self.assertEqual(r.returncode, 2, r.stdout)
                self.assertIn("may change only test customers", r.stdout)
                self.assertEqual(self.box.calls_made(), [])
        # A test customer made into a real one fails customers.yml's own check (c0001-c0099 are test codes) first.
        r = self.box.cluster("sync", "--yes", "--test-customers-file",
                             self.write(lambda t: t.replace("    test: true\n", "")))
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("--test-customers-file", r.stdout)
        self.assertEqual(self.box.calls_made(), [])

    def test_a_broken_file_is_refused(self):
        r = self.box.cluster("sync", "--yes", "--test-customers-file",
                             self.write(lambda t: t.replace("email: t@localhost", "email: not an address")))
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("--test-customers-file", r.stdout)
        self.assertEqual(self.box.calls_made(), [])

    def test_apply_takes_it_for_a_preview_only(self):
        path = self.write(lambda t: t.replace("        email: t@localhost\n", "        email: t@localhost\n        max_gpus: 1\n"))
        r = self.box.cluster("apply", "--yes", "--test-customers-file", path)
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("previews only", r.stdout)
        self.assertEqual(self.box.calls_made(), [])
        r = self.box.cluster("apply", "--dry-run", "--tags", "accounts", "--test-customers-file", path)
        self.assertEqual(r.returncode, 0, r.stdout)
        calls = self.box.calls_made()
        self.assertEqual(len(calls), 1, calls)
        self.assertIn("--check", calls[0])
        self.assertEqual(self.given()["customers"]["c0001"]["users"]["zz01"]["max_gpus"], 1)


if __name__ == "__main__":
    unittest.main()
