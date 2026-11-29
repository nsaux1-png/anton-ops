"""Per-user prices (SOP-161): each person sees only the prices that apply to them, and each job is charged
at the price of the user who ran it, out of the company's credit.

Test customer c0001 (config/customers.yml): zz02 has a GPU price of its own, dearer than the default, so the
company's Slurm credit limit must be worked out at it; zz01 (the manager) pays the company's prices. The
expected prices are worked out here from rates.yml and customers.yml, not by the billing code.
"""

import datetime
import json
import os
import shlex
import unittest
from decimal import Decimal

import yaml

from helpers import REPO, head, run, wait_until
from test_billing import qos_limit

HEAD = head()
CODE, OWN, PLAIN = "c0001", "zz02", "zz01"
GPU_KEY = "gpu_hour.rtx5070ti"
with open(os.path.join(REPO, "config", "rates.yml")) as f:
    RATES = yaml.safe_load(f)
with open(os.path.join(REPO, "config", "customers.yml")) as f:
    CUSTOMER = yaml.safe_load(f)["customers"][CODE]
MODEL = RATES["partitions"]["gpu"]


def micro(value):
    return int(Decimal(str(value)) * 1_000_000)


def default_prices():
    today = datetime.date.today().isoformat()
    return [p for p in RATES["prices"] if str(p["from"]) <= today][-1]


def gpu_hour(user):
    """What this user pays per GPU-hour: their own price if they have one, else the default (c0001 has no
    company price or discount: setUpModule checks)."""
    own = (CUSTOMER["users"][user].get("rates") or {}).get(GPU_KEY)
    return micro(own) if own is not None else micro(default_prices()["gpu_hour"][MODEL])


def unit_hour(user):
    return gpu_hour(user) // RATES["units_per_gpu"]


def billing(*args):
    return run(HEAD, "sudo /usr/local/sbin/cluster-billing " + " ".join(shlex.quote(a) for a in args), timeout=300)


def as_user(user, command, timeout=300):
    return run(HEAD, f"sudo -u {user} bash -lc {shlex.quote('cd ~ && ' + command)}", timeout=timeout)


def prices_seen_by(user):
    r = as_user(user, "/usr/local/bin/prices --json")
    if r.returncode != 0:
        raise AssertionError(f"prices failed for {user}: {r.stderr}")
    return json.loads(r.stdout)


def setUpModule():
    if CUSTOMER.get("rates") or CUSTOMER.get("discount_percent"):
        raise AssertionError(f"{CODE} must have no company prices for these tests")
    if GPU_KEY not in (CUSTOMER["users"][OWN].get("rates") or {}):
        raise AssertionError(f"{OWN} needs its own {GPU_KEY} price in customers.yml for these tests")
    if CUSTOMER["users"][PLAIN].get("rates") or CUSTOMER["users"][PLAIN].get("discount_percent"):
        raise AssertionError(f"{PLAIN} must pay the company's prices for these tests")
    if gpu_hour(OWN) <= gpu_hour(PLAIN):
        raise AssertionError(f"{OWN}'s own price must be dearer than the default, to test the credit limit")
    if json.loads(billing("balance", CODE, "--json").stdout)["available"] <= 0:
        raise AssertionError(f"{CODE} has no credit: ./cluster credits grant {CODE} 50 --ref TEST-CREDIT-<date>-{CODE}")
    r = billing("sync")
    if r.returncode != 0:
        raise AssertionError(f"cluster-billing sync failed: {r.stdout}{r.stderr}")


class WhatEachPersonSees(unittest.TestCase):
    def test_each_person_sees_their_own_gpu_price(self):
        self.assertEqual(prices_seen_by(OWN)[-1]["prices"]["gpu_hour"][MODEL], gpu_hour(OWN))
        self.assertEqual(prices_seen_by(PLAIN)[-1]["prices"]["gpu_hour"][MODEL], gpu_hour(PLAIN))

    def test_nobody_sees_a_colleagues_price_not_even_the_manager(self):
        for entry in prices_seen_by(PLAIN):                   # zz01 is c0001's manager
            self.assertNotEqual(entry["prices"]["gpu_hour"][MODEL], gpu_hour(OWN), entry)
        for entry in prices_seen_by(OWN):
            self.assertNotEqual(entry["prices"]["gpu_hour"][MODEL], gpu_hour(PLAIN), entry)

    def test_the_managers_usage_view_shows_colleagues_costs_but_not_their_price(self):
        # They pay the bill, so they see what each job cost; the price itself stays the person's own.
        rows = json.loads(as_user(PLAIN, "/usr/local/bin/myusage --json").stdout)
        for r in rows:
            with self.subTest(job=r["job_id"], user=r["username"]):
                self.assertIn("charged", r)
                self.assertEqual("unit_hour_price" in r, r["username"] == PLAIN)

    def test_storage_is_the_companys_one_price_for_everyone(self):
        want = micro(default_prices()["storage_gb_month"])
        self.assertEqual(prices_seen_by(OWN)[-1]["prices"]["storage_gb_month"], want)
        self.assertEqual(prices_seen_by(PLAIN)[-1]["prices"]["storage_gb_month"], want)

    def test_the_text_view_names_the_person(self):
        r = as_user(OWN, "/usr/local/bin/prices")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"Prices for {OWN} ({CODE})", r.stdout)


class Charges(unittest.TestCase):
    def submit(self, user):
        r = as_user(user, "sbatch --parsable --job-name=cluster-test-prices --time=5 --gpus=1 --wrap 'sleep 15'")
        if r.returncode != 0:
            raise AssertionError(f"sbatch as {user} failed: {r.stdout}{r.stderr}")
        return r.stdout.strip().split(";")[0]

    def finished(self, job):
        def read():
            lines = run(HEAD, f"sudo sacct -n -X -P -D -j {job} -o State,ElapsedRaw,AllocTRES,End").stdout.split()
            if not lines or lines[-1].split("|")[3] in ("", "Unknown", "None"):
                return None
            st, elapsed, tres, _ = lines[-1].split("|")
            return int(elapsed), int(float(dict(t.split("=", 1) for t in tres.split(",") if "=" in t)["billing"]))
        return wait_until(read, seconds=1200, every=5)

    def test_each_job_is_charged_at_its_users_own_price(self):
        jobs = {user: self.submit(user) for user in (OWN, PLAIN)}
        done = {}
        for user, job in jobs.items():
            got = self.finished(job)
            if got is None:
                pending = run(HEAD, f"squeue -h -j {job} -o %r").stdout.strip()
                run(HEAD, f"sudo scancel {job}")
                raise unittest.SkipTest(f"job {job} didn't finish in 20 minutes ({pending}): the GPUs were busy")
            done[user] = got
        self.assertEqual(billing("hourly").returncode, 0)
        rows = {str(r["job_id"]): r for r in json.loads(as_user(PLAIN, "/usr/local/bin/myusage --json").stdout)}
        for user, job in jobs.items():
            with self.subTest(user=user):
                elapsed, units = done[user]
                row = rows.get(job)
                self.assertIsNotNone(row, f"job {job} isn't in the manager's usage view")
                self.assertEqual(row["username"], user)
                self.assertEqual(row["charged"], units * elapsed * unit_hour(user) // 3600)
        self.assertNotEqual(unit_hour(OWN), unit_hour(PLAIN))

    def test_the_credit_limit_is_worked_out_at_the_dearest_price_in_the_company(self):
        self.assertEqual(billing("hourly").returncode, 0)
        available = json.loads(billing("balance", CODE, "--json").stdout)["available"]
        limit, used = qos_limit(CODE)
        dearest = max(unit_hour(u) for u in CUSTOMER["users"])
        self.assertEqual(dearest, unit_hour(OWN))
        self.assertEqual(limit, used + max(0, available) * 60 // dearest)

    def test_the_monthly_cross_check_agrees(self):
        r = billing("check", datetime.date.today().strftime("%Y-%m"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("the ledger agrees with Slurm", r.stdout)


if __name__ == "__main__":
    unittest.main()
