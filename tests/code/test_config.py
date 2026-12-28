"""Tests for clusterlib.config: checking customers.yml, IDs, usernames, and the text edits."""

import os
import random
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__)))))

from clusterlib import config as cfg   # noqa: E402

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOlIa7dt5DISYUNqy1KetIR7aipepSVvgF5WjS1QB/5c alice@laptop"
PHONE = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIN5OhRbbsluoyujaa+cdoW7P4tZqqQnYfh4oOtJHdD5p alice phone"
OTHER = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIF9tLBvciwMTpraGT3H7pO85jVbd8W8G28efR+ig339I bob@desk"

SAMPLE = f"""# Customers (test sample)
defaults:
  storage_gb: 150   # per customer
  max_gpus: 4

customers:
  c0001:
    name: Test customer 1
    test: true
    storage_gb: 1
    users:
      zz01:
        name: Test user 1
        email: test@localhost
        ssh_key_file: /etc/cluster/test-keys/zz01.pub
        role: manager
  c4821:
    name: Acme Robotics
    billing_email: ap@acme.example
    users:   # people
      kx47:
        name: Alice Chen
        email: alice@acme.example
        ssh_keys:
          - {KEY}
        max_gpus: 6   # override
  c5000:
    name: Empty Co
    users: {{}}
"""


class Checking(unittest.TestCase):
    def config(self, text=SAMPLE):
        return cfg.parse(text)

    def test_the_sample_is_fine(self):
        self.assertEqual(cfg.problems(self.config()), [])

    def assertProblem(self, text, fragment):
        found = cfg.problems(cfg.parse(text))
        self.assertTrue(any(fragment in p for p in found), found)

    def test_customer_code_format(self):
        self.assertProblem(SAMPLE.replace("  c4821:", "  acme:"), "code must be 'c' and four digits")

    def test_test_customers_use_reserved_codes(self):
        self.assertProblem(SAMPLE.replace("  c4821:\n    name: Acme Robotics\n",
                                          "  c4821:\n    name: Acme Robotics\n    test: true\n"),
                           "test customers must be c0001-c0099")
        self.assertProblem(SAMPLE.replace("    test: true\n", ""), "c0001-c0099 are for test customers")

    def test_usernames(self):
        self.assertProblem(SAMPLE.replace("kx47", "kl47"), "two letters (not i, l or o)")
        self.assertProblem(SAMPLE.replace("kx47", "zz47"), "zz is for tests")
        self.assertProblem(SAMPLE.replace("zz01", "ab01"), "test customers' users are zz01-zz99")
        self.assertProblem(SAMPLE.replace("kx47", "kx477"), "two letters")

    def test_a_username_can_only_appear_once(self):
        twice = SAMPLE.replace("    users: {}\n", f"    users:\n      kx47:\n        name: X\n        email: x@y\n        ssh_keys: [{OTHER}]\n")
        self.assertProblem(twice, "also listed under")

    def test_required_user_fields(self):
        self.assertProblem(SAMPLE.replace("        email: alice@acme.example\n", ""), "needs one email address")
        for bad in ("alice@acme.example, eve@evil.example", "Alice <alice@acme.example>", "alice", "a b@c.example"):
            with self.subTest(email=bad):
                self.assertProblem(SAMPLE.replace("alice@acme.example", f'"{bad}"'), "needs one email address")
        self.assertProblem(SAMPLE.replace(f"        ssh_keys:\n          - {KEY}\n", ""), "needs ssh_keys")
        self.assertProblem(SAMPLE.replace(KEY, "not-a-key"), "doesn't look like an SSH public key")

    def test_ssh_keys(self):
        two = SAMPLE.replace(f"          - {KEY}\n", f"          - {KEY}\n          - {PHONE}\n")
        self.assertEqual(cfg.problems(cfg.parse(two)), [])
        # a key must really decode, not just look right
        self.assertProblem(SAMPLE.replace(KEY, "ssh-ed25519 not a key!"), "doesn't look like an SSH public key")
        self.assertProblem(SAMPLE.replace(KEY, "ssh-ed25519 AAAAB3NzaC1yc2EAAAADAQABAAABAQ== x"), "doesn't look like")
        self.assertProblem(SAMPLE.replace(f"          - {KEY}\n", "          - -----BEGIN OPENSSH PRIVATE KEY-----\n"),
                           "doesn't look like")
        self.assertProblem(SAMPLE.replace(f"        ssh_keys:\n          - {KEY}\n", "        ssh_keys: []\n"),
                           "at least one key")
        self.assertProblem(SAMPLE.replace(f"        ssh_keys:\n          - {KEY}\n", f"        ssh_keys: {KEY}\n"),
                           "must be a list")
        # the old single-key field gets a pointer to the new one
        self.assertProblem(SAMPLE.replace(f"        ssh_keys:\n          - {KEY}\n", f"        ssh_key: {KEY}\n"),
                           "ssh_key is now ssh_keys")

    def test_a_key_must_be_whole_and_its_comment_plain_text(self):
        kind, data, _ = OTHER.split(" ", 2)
        self.assertFalse(cfg.is_public_key(f"{kind} {data[:-8]} cut short"))
        self.assertFalse(cfg.is_public_key("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAA laptop"))      # the type, no key
        self.assertFalse(cfg.is_public_key(OTHER + "\x1b[2J"))                                 # terminal escapes
        self.assertFalse(cfg.is_public_key('command="/bin/sh" ' + OTHER))                     # options
        self.assertFalse(cfg.is_public_key(OTHER + "\nssh-ed25519 AAAA second"))
        self.assertTrue(cfg.is_public_key(OTHER))
        # every type ssh-keygen makes here
        import os, subprocess, tempfile
        with tempfile.TemporaryDirectory() as d:
            for kind, bits in [("ed25519", None), ("rsa", "2048"), ("ecdsa", "256"), ("ecdsa", "384"), ("ecdsa", "521")]:
                path = os.path.join(d, f"{kind}{bits}")
                subprocess.run(["ssh-keygen", "-q", "-t", kind, *(["-b", bits] if bits else []), "-N", "", "-C",
                                "me@laptop", "-f", path], check=True)
                with open(path + ".pub") as f:
                    self.assertTrue(cfg.is_public_key(f.read().strip()), (kind, bits))

    def test_a_key_is_never_shared_between_people(self):
        shared = SAMPLE.replace("    users: {}\n", f"    users:\n      bt82:\n        name: Bob\n        email: b@x.example\n"
                                                    f"        ssh_keys: [\"{KEY.rsplit(' ', 1)[0]} bob's copy\"]\n")
        self.assertProblem(shared, "is also kx47's; everyone needs their own key")
        twice = SAMPLE.replace(f"          - {KEY}\n", f"          - {KEY}\n          - {KEY.replace('alice@laptop', 'again')}\n")
        self.assertProblem(twice, "is listed twice")

    def test_fingerprints_match_ssh_keygen(self):
        import subprocess, tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".pub") as f:
            f.write(KEY + "\n"); f.flush()
            out = subprocess.run(["ssh-keygen", "-lf", f.name], capture_output=True, text=True).stdout
        self.assertEqual(out.split()[1], cfg.fingerprint(KEY))

    def test_only_test_users_may_use_key_files(self):
        self.assertProblem(SAMPLE.replace(f"ssh_keys:\n          - {KEY}", "ssh_key_file: /tmp/k.pub"), "only for test users")

    def test_status_role_and_numbers(self):
        self.assertProblem(SAMPLE.replace("role: manager", "role: boss"), "role must be one of")
        self.assertProblem(SAMPLE.replace("max_gpus: 6", "max_gpus: -1"), "max_gpus must be a whole number")
        self.assertProblem(SAMPLE.replace("storage_gb: 1\n", "storage_gb: 0\n"), "storage_gb must be")
        self.assertProblem(SAMPLE.replace("storage_gb: 150", "storage_gb: lots"), "defaults: storage_gb")
        self.assertProblem(SAMPLE.replace("        max_gpus: 6", "        status: gone"), "status must be one of")

    def test_unknown_fields_are_caught(self):
        self.assertProblem(SAMPLE.replace("        max_gpus: 6", "        max_gpu: 6"), "unknown field 'max_gpu'")
        self.assertProblem(SAMPLE.replace("    billing_email:", "    billing_mail:"), "unknown field 'billing_mail'")

    def test_check_raises_with_every_problem(self):
        with self.assertRaises(cfg.ConfigError) as e:
            cfg.check(cfg.parse(SAMPLE.replace("kx47", "kl47").replace("role: manager", "role: boss")))
        self.assertIn("two letters", str(e.exception))
        self.assertIn("role must be", str(e.exception))


class Ids(unittest.TestCase):
    def test_allocation_starts_at_the_ranges_and_is_ordered(self):
        uids, added = cfg.allocate(cfg.parse(SAMPLE), {"users": {}, "groups": {}})
        self.assertEqual(uids["groups"], {"c0001": 20000, "c4821": 20001, "c5000": 20002})
        self.assertEqual(uids["users"], {"zz01": 10100, "kx47": 10101})
        self.assertEqual(len(added), 5)

    def test_existing_ids_never_change_and_removed_ones_are_never_reused(self):
        old = {"users": {"gone": 10100, "kx47": 10105}, "groups": {"c9999": 20007}}
        uids, added = cfg.allocate(cfg.parse(SAMPLE), old)
        self.assertEqual(uids["users"]["gone"], 10100)          # kept, though no longer configured
        self.assertEqual(uids["users"]["kx47"], 10105)          # unchanged
        self.assertEqual(uids["users"]["zz01"], 10106)          # after the highest ever given
        self.assertEqual(uids["groups"]["c0001"], 20008)
        self.assertNotIn("kx47=", " ".join(added))

    def test_allocation_is_stable(self):
        once, _ = cfg.allocate(cfg.parse(SAMPLE), {"users": {}, "groups": {}})
        twice, added = cfg.allocate(cfg.parse(SAMPLE), once)
        self.assertEqual(once, twice)
        self.assertEqual(added, [])

    def test_uids_file_round_trips(self):
        uids, _ = cfg.allocate(cfg.parse(SAMPLE), {"users": {}, "groups": {}})
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".yml", delete=False) as f:
            f.write(cfg.format_uids(uids))
        try:
            self.assertEqual(cfg.load_uids(f.name), uids)
        finally:
            os.unlink(f.name)


class Accounts(unittest.TestCase):
    def test_defaults_are_applied_and_ids_attached(self):
        config = cfg.parse(SAMPLE)
        uids, _ = cfg.allocate(config, {"users": {}, "groups": {}})
        acc = cfg.accounts(config, uids)
        byname = {u["name"]: u for u in acc["users"]}
        self.assertEqual(byname["kx47"]["max_gpus"], 6)
        self.assertEqual(byname["zz01"]["max_gpus"], 4)
        self.assertEqual(byname["zz01"]["role"], "manager")
        self.assertEqual(byname["kx47"]["status"], "active")
        self.assertEqual(byname["kx47"]["gid"], uids["groups"]["c4821"])
        bycode = {c["code"]: c for c in acc["customers"]}
        self.assertEqual(bycode["c4821"]["storage_gb"], 150)
        self.assertEqual(bycode["c0001"]["storage_gb"], 1)
        self.assertTrue(bycode["c0001"]["test"])

    def test_quota_spec_lists_each_customers_folders(self):
        config = cfg.parse(SAMPLE)
        uids, _ = cfg.allocate(config, {"users": {}, "groups": {}})
        spec = cfg.quota_spec(cfg.accounts(config, uids))
        self.assertEqual(spec["mount"], "/raiddrive")
        by_gid = {c["gid"]: c for c in spec["customers"]}
        acme = by_gid[uids["groups"]["c4821"]]
        self.assertEqual(acme["limit_gb"], 150)
        self.assertEqual(acme["dirs"], ["/raiddrive/cluster/projects/c4821", "/raiddrive/cluster/home/kx47"])
        self.assertEqual(by_gid[uids["groups"]["c5000"]]["dirs"], ["/raiddrive/cluster/projects/c5000"])

    def test_missing_ids_are_an_error(self):
        with self.assertRaises(cfg.ConfigError):
            cfg.accounts(cfg.parse(SAMPLE), {"users": {}, "groups": {}})


class Names(unittest.TestCase):
    def test_usernames_follow_the_rules(self):
        rng = random.Random(1)
        names = {cfg.new_username(set(), rng) for _ in range(5000)}
        for name in names:
            self.assertRegex(name, cfg.REAL_USERNAME_RE)
            self.assertFalse(name.startswith("zz"))
        self.assertGreater(len(names), 4000)   # random, not a short cycle

    def test_usernames_avoid_taken_ones(self):
        rng = random.Random(2)
        taken = set()
        for _ in range(2000):
            taken.add(cfg.new_username(taken, rng))
        self.assertEqual(len(taken), 2000)

    def test_customer_codes(self):
        rng = random.Random(3)
        codes = {cfg.new_customer_code(set(), rng) for _ in range(2000)}
        for code in codes:
            self.assertRegex(code, cfg.CUSTOMER_RE)
            self.assertGreater(int(code[1:]), cfg.TEST_CUSTOMER_MAX)


class Limits(unittest.TestCase):
    CONFIG = {"defaults": {"storage_gb": 150, "max_gpus": 4, "max_queued_jobs": 500, "max_running_jobs": None,
                           "max_job_days": 7},
              "customers": {"c4821": {"name": "Acme", "max_gpus": 6, "max_job_days": 3, "company_max_gpus": 8,
                                      "users": {"kx47": {"name": "A", "email": "a@x", "max_gpus": 2,
                                                         "max_running_jobs": 5, "ssh_keys": [KEY]},
                                                "bt82": {"name": "B", "email": "b@x", "ssh_keys": [PHONE]}}},
                            "c5000": {"name": "Other", "users": {"qr12": {"name": "Q", "email": "q@x",
                                                                          "ssh_keys": [OTHER]}}}}}

    def limits(self, code, user):
        c = self.CONFIG["customers"][code]
        return cfg.user_limits(self.CONFIG, code, c["users"][user])

    def test_each_level_wins_over_the_one_below(self):
        kx47 = self.limits("c4821", "kx47")
        self.assertEqual(kx47["max_gpus"], (2, "the user's own"))
        self.assertEqual(kx47["max_running_jobs"], (5, "the user's own"))
        self.assertEqual(kx47["max_job_days"], (3, "the company's"))
        self.assertEqual(kx47["max_queued_jobs"], (500, "the default"))
        bt82 = self.limits("c4821", "bt82")
        self.assertEqual(bt82["max_gpus"], (6, "the company's"))     # the company's per-user setting, not the default 4
        self.assertEqual(bt82["max_running_jobs"], (None, "the default"))
        qr12 = self.limits("c5000", "qr12")
        self.assertEqual({k: v for k, (v, _) in qr12.items()},
                         {"max_gpus": 4, "max_queued_jobs": 500, "max_running_jobs": None, "max_job_days": 7})

    def test_accounts_carry_the_resolved_limits_and_the_company_totals(self):
        uids = {"groups": {"c4821": 20001, "c5000": 20002}, "users": {"kx47": 10101, "bt82": 10102, "qr12": 10103}}
        acc = cfg.accounts(self.CONFIG, uids)
        users = {u["name"]: u for u in acc["users"]}
        self.assertEqual((users["bt82"]["max_gpus"], users["bt82"]["max_job_days"]), (6, 3))
        self.assertEqual(users["kx47"]["max_running_jobs"], 5)
        customers = {c["code"]: c for c in acc["customers"]}
        self.assertEqual(customers["c4821"]["company_max_gpus"], 8)
        self.assertIsNone(customers["c5000"]["company_max_gpus"])

    def test_an_older_defaults_block_gets_the_built_in_limits(self):
        old = {"defaults": {"storage_gb": 150, "max_gpus": 4}, "customers": self.CONFIG["customers"]}
        self.assertEqual(cfg.user_limits(old, "c5000", {})["max_queued_jobs"], (500, "the default"))
        self.assertEqual(cfg.problems(old), [])

    def test_bad_limits_are_refused(self):
        import copy
        for where, key, value, words in [("user", "max_job_days", 8, "1 to 7"), ("user", "max_job_days", 0, "1 to 7"),
                                         ("user", "max_queued_jobs", None, "whole number"),
                                         ("company", "company_max_gpus", -1, "whole number"),
                                         ("user", "max_gpus", "lots", "whole number"),
                                         ("defaults", "max_job_days", 30, "1 to 7")]:
            with self.subTest(where=where, key=key, value=value):
                c = copy.deepcopy(self.CONFIG)
                target = (c["defaults"] if where == "defaults" else c["customers"]["c4821"] if where == "company"
                          else c["customers"]["c4821"]["users"]["kx47"])
                target[key] = value
                self.assertTrue(any(words in p for p in cfg.problems(c)), cfg.problems(c))
        self.assertEqual(cfg.problems(self.CONFIG), [])
        ok = copy.deepcopy(self.CONFIG)
        ok["customers"]["c4821"]["users"]["kx47"]["max_running_jobs"] = None      # null: no limit, allowed
        ok["customers"]["c4821"]["company_max_queued_jobs"] = None
        self.assertEqual(cfg.problems(ok), [])


class ScratchLimits(unittest.TestCase):
    def test_each_users_scratch_limit_is_their_gpus_worth(self):
        accounts = {"customers": [{"code": "c4821", "company_max_gpus": 3}, {"code": "c5000", "company_max_gpus": None}],
                    "users": [{"name": "kx47", "customer": "c4821", "max_gpus": 6},     # the company's 3 wins
                              {"name": "bt82", "customer": "c4821", "max_gpus": 1},
                              {"name": "qr12", "customer": "c5000", "max_gpus": 40},    # more than the node has
                              {"name": "ab12", "customer": "c5000", "max_gpus": 0}]}
        self.assertEqual(cfg.scratch_limits(accounts, 350, 10),
                         {"kx47": 1050, "bt82": 350, "qr12": 3500, "ab12": 1})       # 0 GPUs: 1 GiB, never "no limit"

    def test_the_real_config_gives_every_user_a_limit_within_the_disk(self):
        import yaml
        with open(os.path.join(cfg.REPO, "config", "nodes.yml")) as f:
            node = yaml.safe_load(f)["all"]["children"]["compute"]["children"]["gpu_nodes"]["hosts"]["douglas1"]
        config = cfg.load()
        uids, _ = cfg.allocate(config, cfg.load_uids())       # users added since the last apply get IDs then
        limits = cfg.scratch_limits(cfg.accounts(config, uids), node["scratch_gib_per_gpu"], node["gpu_count"])
        disk_gib = node["slurm_tmp_disk_mb"] * 10**6 / 2**30
        self.assertLessEqual(node["scratch_gib_per_gpu"] * node["gpu_count"], disk_gib)
        self.assertTrue(all(0 < g <= disk_gib for g in limits.values()), limits)


class TextEdits(unittest.TestCase):
    def test_add_user_keeps_comments_and_other_users(self):
        out = cfg.add_user_text(SAMPLE, "c4821", "bt82", {"name": "Bob Smith", "email": "bob@acme.example", "ssh_keys": [OTHER]})
        self.assertIn("users:   # people", out)
        self.assertIn("        max_gpus: 6   # override", out)
        self.assertIn("# Customers (test sample)", out)
        users = cfg.parse(out)["customers"]["c4821"]["users"]
        self.assertEqual(set(users), {"kx47", "bt82"})
        self.assertEqual(users["bt82"]["name"], "Bob Smith")
        self.assertEqual(cfg.problems(cfg.parse(out)), [])

    def test_add_first_user_to_an_empty_customer(self):
        out = cfg.add_user_text(SAMPLE, "c5000", "qr12", {"name": "Q R", "email": "q@r.example", "ssh_keys": [OTHER]})
        self.assertEqual(set(cfg.parse(out)["customers"]["c5000"]["users"]), {"qr12"})
        self.assertEqual(cfg.problems(cfg.parse(out)), [])

    def test_awkward_values_are_quoted_safely(self):
        name = 'Zoë "Z" O\'Neil: #1'
        out = cfg.add_user_text(SAMPLE, "c4821", "bt82", {"name": name, "email": "z@x.example", "ssh_keys": [KEY]})
        self.assertEqual(cfg.parse(out)["customers"]["c4821"]["users"]["bt82"]["name"], name)

    def test_add_user_to_unknown_customer(self):
        with self.assertRaises(cfg.ConfigError):
            cfg.add_user_text(SAMPLE, "c7777", "bt82", {"name": "B", "email": "b@x", "ssh_keys": [KEY]})

    def test_unusual_layout_is_refused_not_mangled(self):
        flow = SAMPLE.replace("    users:   # people\n      kx47:", "    users: {kx47: {name: A, email: a@b, ssh_keys: [x]}}\n      xx47:")
        with self.assertRaises(cfg.ConfigError):
            cfg.add_user_text(flow, "c4821", "bt82", {"name": "B", "email": "b@x", "ssh_keys": [KEY]})

    def test_a_user_whose_line_ends_in_a_comment_can_be_changed(self):
        text = SAMPLE.replace("      kx47:\n", "      kx47:          # why this user is here\n")
        self.assertIn("# why this user is here", text)
        out = cfg.set_user_field_text(text, "kx47", "max_gpus", 2)
        self.assertEqual(cfg.parse(out)["customers"]["c4821"]["users"]["kx47"]["max_gpus"], 2)
        self.assertIn("      kx47:          # why this user is here\n", out, "the comment stays")
        out = cfg.add_user_key_text(text, "kx47", PHONE)
        self.assertIn(PHONE, cfg.parse(out)["customers"]["c4821"]["users"]["kx47"]["ssh_keys"])

    def test_set_user_field_replaces_or_adds(self):
        out = cfg.set_user_field_text(SAMPLE, "kx47", "max_gpus", 2)
        self.assertEqual(cfg.parse(out)["customers"]["c4821"]["users"]["kx47"]["max_gpus"], 2)
        self.assertIn("        max_gpus: 2   # override", out)
        out = cfg.set_user_field_text(SAMPLE, "kx47", "status", "suspended")
        self.assertEqual(cfg.parse(out)["customers"]["c4821"]["users"]["kx47"]["status"], "suspended")
        self.assertEqual(cfg.parse(out)["customers"]["c0001"]["users"]["zz01"].get("status"), None)

    def test_add_user_with_two_keys_writes_a_list(self):
        out = cfg.add_user_text(SAMPLE, "c4821", "bt82", {"name": "B", "email": "b@x.example", "ssh_keys": [OTHER, PHONE]})
        self.assertIn(f'        ssh_keys:\n          - "{OTHER}"\n          - "{PHONE}"', out)
        self.assertEqual(cfg.parse(out)["customers"]["c4821"]["users"]["bt82"]["ssh_keys"], [OTHER, PHONE])
        self.assertEqual(cfg.problems(cfg.parse(out)), [])

    def test_add_a_key(self):
        out = cfg.add_user_key_text(SAMPLE, "kx47", PHONE)
        self.assertEqual(cfg.find_user(cfg.parse(out), "kx47")[1]["ssh_keys"], [KEY, PHONE])
        self.assertIn("        max_gpus: 6   # override", out)        # the rest of the user is untouched
        self.assertEqual(cfg.problems(cfg.parse(out)), [])
        with self.assertRaisesRegex(cfg.ConfigError, "already has key"):
            cfg.add_user_key_text(out, "kx47", PHONE.replace("alice phone", "same key, new comment"))
        with self.assertRaisesRegex(cfg.ConfigError, "doesn't look like"):
            cfg.add_user_key_text(SAMPLE, "kx47", "ssh-ed25519 nope")
        with self.assertRaises(cfg.ConfigError):
            cfg.add_user_key_text(SAMPLE, "nope", PHONE)

    def test_add_a_key_to_the_last_user_in_the_file(self):
        text = SAMPLE.replace("  c5000:\n    name: Empty Co\n    users: {}\n", "")
        out = cfg.add_user_key_text(text, "kx47", PHONE)
        self.assertEqual(cfg.find_user(cfg.parse(out), "kx47")[1]["ssh_keys"], [KEY, PHONE])

    def test_a_new_key_never_lands_under_the_next_customers_comment(self):
        text = SAMPLE.replace("        max_gpus: 6   # override\n", "").replace(
            "  c5000:\n", "\n  # Empty Co, added later\n  c5000:\n")
        out = cfg.add_user_key_text(text, "kx47", PHONE)
        lines = out.splitlines()
        self.assertLess(lines.index(f'          - "{PHONE}"'), lines.index("  # Empty Co, added later"))
        self.assertEqual(cfg.find_user(cfg.parse(out), "kx47")[1]["ssh_keys"], [KEY, PHONE])

    def test_remove_a_key_by_fingerprint_comment_or_key(self):
        two = cfg.add_user_key_text(SAMPLE, "kx47", PHONE)
        for which in (cfg.fingerprint(PHONE), "phone", PHONE):
            out = cfg.remove_user_key_text(two, "kx47", which)
            self.assertEqual(cfg.find_user(cfg.parse(out), "kx47")[1]["ssh_keys"], [KEY], which)
            self.assertEqual(out, SAMPLE)
        with self.assertRaisesRegex(cfg.ConfigError, "more than one key matches"):
            cfg.remove_user_key_text(two, "kx47", "alice")
        with self.assertRaisesRegex(cfg.ConfigError, "no key matches"):
            cfg.remove_user_key_text(two, "kx47", "tablet")

    def test_the_last_key_cant_be_removed(self):
        with self.assertRaisesRegex(cfg.ConfigError, "only key.*suspend"):
            cfg.remove_user_key_text(SAMPLE, "kx47", "laptop")

    def test_keys_arent_set_as_a_field(self):
        with self.assertRaisesRegex(cfg.ConfigError, "user key add"):
            cfg.set_user_field_text(SAMPLE, "kx47", "ssh_keys", [KEY])

    def test_set_unknown_user_or_field(self):
        with self.assertRaises(cfg.ConfigError):
            cfg.set_user_field_text(SAMPLE, "nope", "status", "removed")
        with self.assertRaises(cfg.ConfigError):
            cfg.set_user_field_text(SAMPLE, "kx47", "shoe_size", 9)

    def test_add_customer(self):
        out = cfg.add_customer_text(SAMPLE, "c6000", {"name": "New Co", "storage_gb": 500})
        c = cfg.parse(out)["customers"]["c6000"]
        self.assertEqual(c["storage_gb"], 500)
        self.assertEqual(c["users"], {})
        self.assertEqual(cfg.problems(cfg.parse(out)), [])
        out2 = cfg.add_user_text(out, "c6000", "ab12", {"name": "A B", "email": "a@b.example", "ssh_keys": [OTHER]})
        self.assertIn("ab12", cfg.parse(out2)["customers"]["c6000"]["users"])

    def test_set_customer_field(self):
        out = cfg.set_customer_field_text(SAMPLE, "c4821", "storage_gb", 1000)
        self.assertEqual(cfg.parse(out)["customers"]["c4821"]["storage_gb"], 1000)
        out = cfg.set_customer_field_text(out, "c4821", "storage_gb", 2000)
        self.assertEqual(cfg.parse(out)["customers"]["c4821"]["storage_gb"], 2000)
        self.assertEqual(out.count("storage_gb: 2000"), 1)

    def test_find_user(self):
        self.assertEqual(cfg.find_user(cfg.parse(SAMPLE), "kx47")[0], "c4821")
        with self.assertRaises(cfg.ConfigError):
            cfg.find_user(cfg.parse(SAMPLE), "nobody")


if __name__ == "__main__":
    unittest.main()
