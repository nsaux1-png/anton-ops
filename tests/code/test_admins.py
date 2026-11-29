"""Tests for clusterlib.admins: checking config/admins.yml (SOP-108), and the real file passing."""

import copy
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__)))))

from clusterlib import admins, config as cfg   # noqa: E402

CUSTOMER_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOlIa7dt5DISYUNqy1KetIR7aipepSVvgF5WjS1QB/5c alice@laptop"
MAC = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFkUG2e6Lv0b4pFv1k3XvVf8sHqzS0b4vNQm9uJk2YdZ admin mac"
PHONE = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIGu0M05kVvBhKwXeexgx4RBmjkJdZejHmaPK9dlce1H5 admin phone"

CUSTOMERS = {
    "defaults": {"storage_gb": 150, "max_gpus": 4},
    "customers": {
        "c4821": {"name": "Acme", "users": {
            "kx47": {"name": "Alice", "email": "alice@acme.example", "ssh_keys": [CUSTOMER_KEY]}}},
    },
}
GOOD = {"admins": {"papaya": {"name": "Nicolas", "keys": [MAC, PHONE]}}}


def with_admin(**fields):
    a = copy.deepcopy(GOOD)
    a["admins"]["papaya"].update(fields)
    return a


class Checks(unittest.TestCase):
    def assertProblem(self, admin_config, words, customers=CUSTOMERS):
        found = admins.problems(admin_config, customers)
        self.assertTrue(any(words in p for p in found), found)

    def test_good_file_passes(self):
        self.assertEqual(admins.problems(GOOD, CUSTOMERS), [])

    def test_an_admin_with_no_keys_is_refused(self):
        self.assertProblem(with_admin(keys=[]), "needs at least one key")
        self.assertProblem(with_admin(keys=None), "needs at least one key")

    def test_no_admins_at_all_is_refused(self):
        self.assertProblem({"admins": {}}, "at least one admin account")
        self.assertProblem({}, "at least one admin account")

    def test_a_customers_key_is_refused_even_with_another_comment(self):
        reused = CUSTOMER_KEY.rsplit(" ", 1)[0] + " my admin key"
        self.assertProblem(with_admin(keys=[MAC, reused]), "is also customer kx47's key")

    def test_a_key_listed_twice_is_refused(self):
        self.assertProblem(with_admin(keys=[MAC, MAC.replace("admin mac", "again")]), "listed twice")
        two = copy.deepcopy(GOOD)
        two["admins"]["albert"] = {"name": "Albert", "keys": [PHONE.replace("admin phone", "albert")]}
        self.assertProblem(two, "listed twice (also under papaya)")

    def test_a_key_without_a_device_comment_is_refused(self):
        self.assertProblem(with_admin(keys=[" ".join(MAC.split()[:2])]), "which device")

    def test_something_that_isnt_a_key_is_refused(self):
        self.assertProblem(with_admin(keys=["ssh-ed25519 not a key!"]), "doesn't look like an SSH public key")
        self.assertProblem(with_admin(keys=["-----BEGIN OPENSSH PRIVATE KEY-----"]), "doesn't look like")
        self.assertProblem(with_admin(keys=[42]), "doesn't look like")

    def test_the_head_nodes_admin_must_stay_listed(self):
        # Removing it would delete its key file everywhere and lock ./cluster and Ansible out.
        self.assertEqual(admins.problems(GOOD, CUSTOMERS, "papaya"), [])
        found = admins.problems({"admins": {"albert": {"name": "A", "keys": [MAC]}}}, CUSTOMERS, "papaya")
        self.assertTrue(any("papaya must stay listed" in p for p in found), found)

    def test_the_real_head_admin_is_read_from_the_inventory(self):
        self.assertEqual(admins.head_admin(), "papaya")

    def test_root_is_never_an_admin_account(self):
        self.assertProblem({"admins": {"root": {"name": "x", "keys": [MAC]}}}, "root never logs in")

    def test_customer_names_are_not_admin_accounts(self):
        self.assertProblem({"admins": {"kx47": {"name": "x", "keys": [MAC]}}}, "is a customer's")
        self.assertProblem({"admins": {"zz07": {"name": "x", "keys": [MAC]}}}, "looks like a customer")
        self.assertProblem({"admins": {"c4821": {"name": "x", "keys": [MAC]}}}, "is a customer's")

    def test_bad_account_names_and_fields(self):
        self.assertProblem({"admins": {"Bad Name": {"name": "x", "keys": [MAC]}}}, "must be a Linux username")
        self.assertProblem(with_admin(password="hunter2"), "unknown field 'password'")
        self.assertProblem(with_admin(name=""), "needs a name")
        self.assertProblem({"admins": GOOD["admins"], "extra": 1}, "unknown top-level keys: extra")

    def test_check_raises_with_every_problem(self):
        with self.assertRaises(admins.AdminsError) as e:
            admins.check(with_admin(keys=[], name=""), CUSTOMERS)
        self.assertIn("needs at least one key", str(e.exception))
        self.assertIn("needs a name", str(e.exception))

    def test_key_blob_ignores_the_comment(self):
        self.assertEqual(admins.key_blob(MAC), admins.key_blob(MAC.replace("admin mac", "other")))
        self.assertEqual(admins.key_blob(MAC).split()[0], "ssh-ed25519")

    def test_bad_yaml_is_an_error(self):
        with self.assertRaises(admins.AdminsError):
            admins.parse("admins: [unclosed")
        with self.assertRaises(admins.AdminsError):
            admins.parse("- a list")


class RealFile(unittest.TestCase):
    def test_the_repos_admins_file_passes_with_the_repos_customers(self):
        self.assertEqual(admins.problems(admins.load(), cfg.load(), admins.head_admin()), [])


if __name__ == "__main__":
    unittest.main()
