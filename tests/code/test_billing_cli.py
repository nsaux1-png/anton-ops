"""Tests for clusterlib.billing_cli's hourly steps, with a ledger in memory and canned sacct lines: prices
recorded per user, each job charged at its own user's price in effect when it started, the Slurm credit limit
at the dearest active user's price, the monthly cross-check catching a wrong price, and one customer's bad
settings never stopping the others (SOP-161)."""

import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__)))))

from clusterlib import billing, billing_cli as cli   # noqa: E402
from clusterlib.ledger import Ledger                 # noqa: E402

T0 = datetime.datetime(2026, 11, 2, 12, 0)
HOUR = datetime.timedelta(hours=1)
RATES = {"units_per_gpu": 10, "partitions": {"gpu": "rtx5070ti"}, "tiers": {"gpu": 1},
         "prices": [{"from": datetime.date(2026, 10, 1), "gpu_hour": {"rtx5070ti": "0.50"},
                     "cpu_core_hour": "0.02", "storage_gb_month": "0.05"}]}


def customers(own_price="0.70", status="active"):
    return {"defaults": {"storage_gb": 150, "max_gpus": 4}, "customers": {
        "c4821": {"name": "Acme", "users": {
            "kx47": {"name": "A", "email": "a@x", "ssh_keys": []},
            "bt82": {"name": "B", "email": "b@x", "ssh_keys": [], "status": status,
                     "rates": {"gpu_hour.rtx5070ti": own_price}}}},
        "c5000": {"name": "Other", "users": {"qr12": {"name": "Q", "email": "q@x", "ssh_keys": []}}},
    }}


class FakeLedger(Ledger):
    """The price and job parts of the ledger, in memory. The user_* helpers are the real ones."""

    def __init__(self):
        self.prices, self.jobs, self.available = [], {}, {}

    def prices_at(self, customer, when):
        rows = [p for c, t, p in self.prices if c == customer and t <= when]
        return rows[-1] if rows else None

    def record_prices(self, customer, prices, effective_from):
        latest = [p for c, _, p in self.prices if c == customer]
        if latest and latest[-1] == prices:
            return False
        self.prices.append((customer, effective_from, prices))
        return True

    def price_history(self, customer):
        return [(t, p) for c, t, p in self.prices if c == customer]

    def job(self, db_index):
        return self.jobs.get(db_index)

    def record_job(self, db_index, job_id, customer, username, partition, units, unit_hour_price, started_at):
        self.jobs[db_index] = {"customer": customer, "username": username, "units": units, "charged": 0,
                               "unit_hour_price": unit_hour_price, "started_at": started_at, "refunded": False}

    def charge_job(self, db_index, elapsed_seconds, state, ended_at, operator, at=None):
        j = self.jobs[db_index]
        total = billing.job_cost(j["units"], elapsed_seconds, j["unit_hour_price"])
        delta, j["charged"] = total - j["charged"], total
        return delta

    def refund_job(self, db_index, reason, operator, at=None):
        return 0

    def balance(self, customer, now=None):
        return {"available": self.available.get(customer, 100_000_000)}


def sacct_line(db_index, user, start, elapsed=3600, account="c4821", state="COMPLETED", units=10):
    end = (start + datetime.timedelta(seconds=elapsed)).isoformat()
    return (f"{db_index}|{db_index}|{account}|{user}|gpu|{state}|{start.isoformat()}|{end}|{elapsed}|60|"
            f"billing={units},cpu=5,gres/gpu=1")


class Harness(unittest.TestCase):
    def setUp(self):
        self.ledger = FakeLedger()
        self.said = []
        self.sacct = []
        self.slurm = []
        real_run = cli.run
        self.addCleanup(setattr, cli, "run", real_run)
        real_local = cli.local_to_utc
        self.addCleanup(setattr, cli, "local_to_utc", real_local)
        cli.local_to_utc = lambda dt: dt.replace(tzinfo=None) if dt else None   # the canned times are UTC
        cli.run = self.fake_run

    def fake_run(self, *args):
        if args[0] == "sacct":
            return "\n".join(self.sacct)
        self.slurm.append(args)
        return ""

    def say(self, text):
        self.said.append(text)


class PricesPerUser(Harness):
    def test_every_user_gets_their_own_list_and_only_changes_are_recorded(self):
        cli.sync_prices(self.ledger, customers(), RATES, T0, self.say)
        keys = [c for c, _, _ in self.ledger.prices]
        self.assertEqual(sorted(keys), ["c4821", "c4821/bt82", "c4821/kx47", "c5000", "c5000/qr12"])
        self.assertEqual(self.ledger.prices_at("c4821/bt82", T0)["gpu_hour"]["rtx5070ti"], 700_000)
        self.assertEqual(self.ledger.prices_at("c4821/kx47", T0)["gpu_hour"]["rtx5070ti"], 500_000)
        before = len(self.ledger.prices)
        cli.sync_prices(self.ledger, customers(), RATES, T0 + HOUR, self.say)
        self.assertEqual(len(self.ledger.prices), before, "nothing changed, so nothing is recorded")
        cli.sync_prices(self.ledger, customers("0.80"), RATES, T0 + 2 * HOUR, self.say)
        self.assertEqual(len(self.ledger.prices), before + 1)
        self.assertEqual(self.ledger.user_prices_at("c4821", "bt82", T0 + HOUR)["gpu_hour"]["rtx5070ti"], 700_000)


class JobCharges(Harness):
    def test_each_job_at_its_users_price_from_when_it_started(self):
        cli.sync_prices(self.ledger, customers("0.70"), RATES, T0, self.say)
        cli.sync_prices(self.ledger, customers("0.90"), RATES, T0 + 2 * HOUR, self.say)   # bt82's price goes up
        self.sacct = [sacct_line(1, "bt82", T0 + HOUR),           # started at 0.70, still charged at 0.70
                      sacct_line(2, "kx47", T0 + HOUR),           # the company's price
                      sacct_line(3, "bt82", T0 + 3 * HOUR)]       # started at 0.90
        cli.charge_jobs(self.ledger, customers("0.90"), RATES, T0 + 5 * HOUR, self.say)
        self.assertEqual(self.ledger.jobs[1]["charged"], 700_000)
        self.assertEqual(self.ledger.jobs[2]["charged"], 500_000)
        self.assertEqual(self.ledger.jobs[3]["charged"], 900_000)

    def test_a_job_from_before_the_users_own_list_pays_the_companys(self):
        self.ledger.record_prices("c4821", billing.customer_prices(billing.default_prices_at(RATES, T0), {}), T0)
        cli.sync_prices(self.ledger, customers(), RATES, T0 + 2 * HOUR, self.say)         # bt82's first row
        self.sacct = [sacct_line(1, "bt82", T0 + HOUR)]
        cli.charge_jobs(self.ledger, customers(), RATES, T0 + 5 * HOUR, self.say)
        self.assertEqual(self.ledger.jobs[1]["charged"], 500_000)

    def test_a_job_of_an_account_not_in_the_file_is_left_alone(self):
        cli.sync_prices(self.ledger, customers(), RATES, T0, self.say)
        self.sacct = [sacct_line(1, "zz99", T0 + HOUR, account="c9999")]
        cli.charge_jobs(self.ledger, customers(), RATES, T0 + 5 * HOUR, self.say)
        self.assertEqual(self.ledger.jobs, {})


class CreditLimit(Harness):
    def limit_for(self, config):
        cli.sync_prices(self.ledger, config, RATES, T0, self.say)
        cli.qos_usage = lambda: {"cust-c4821": (None, 0), "cust-c5000": (None, 0)}
        cli.sync_slurm_limits(self.ledger, config, RATES, T0, self.say)
        [cmd] = [a for a in self.slurm if a[:4] == ("sacctmgr", "-i", "modify", "qos") and a[4] == "cust-c4821"]
        return int(cmd[-1].split("=")[-1])

    def setUp(self):
        super().setUp()
        real = cli.qos_usage
        self.addCleanup(setattr, cli, "qos_usage", real)

    def test_worked_out_at_the_dearest_price_of_an_active_user(self):
        # 100 credits at 0.07 per unit-hour (bt82's 0.70 per GPU-hour)
        self.assertEqual(self.limit_for(customers("0.70")), 100_000_000 * 60 // 70_000)

    def test_a_suspended_users_price_doesnt_hold_the_others_back(self):
        self.assertEqual(self.limit_for(customers("5.00", status="suspended")), 100_000_000 * 60 // 50_000)


class CrossCheck(Harness):
    def test_a_job_recorded_at_the_wrong_price_is_reported(self):
        cli.sync_prices(self.ledger, customers(), RATES, T0, self.say)
        self.ledger.record_job(1, "1", "c4821", "bt82", "gpu", 10, 50_000, T0 + HOUR)   # company's, not bt82's
        self.ledger.charge_job(1, 3600, "COMPLETED", None, "t")
        self.sacct = [sacct_line(1, "bt82", T0 + HOUR)]
        out = self.run_check()
        self.assertIn("job record 1 (bt82): charged at 50000 micro-credits per unit-hour, but bt82's price then "
                      "was 70000", out)
        self.assertNotIn("the ledger agrees", out)

    def test_a_job_with_no_price_in_effect_is_reported_not_a_crash(self):
        self.sacct = [sacct_line(1, "bt82", T0 + HOUR)]
        out = self.run_check()
        self.assertIn("no price", out)

    def test_a_right_month_agrees(self):
        cli.sync_prices(self.ledger, customers(), RATES, T0, self.say)
        self.sacct = [sacct_line(1, "bt82", T0 + HOUR), sacct_line(2, "kx47", T0 + HOUR)]
        cli.charge_jobs(self.ledger, customers(), RATES, T0 + 5 * HOUR, self.say)
        self.assertIn("the ledger agrees with Slurm", self.run_check())

    def run_check(self):
        import contextlib
        import io
        buf = io.StringIO()
        args = type("A", (), {"month": "2026-11"})()
        with contextlib.redirect_stdout(buf):
            cli.cmd_check(args, self.ledger, customers(), {}, RATES)
        return buf.getvalue()


class OneBadCustomerDoesntStopTheRest(Harness):
    def test_a_zero_price_is_reported_and_the_others_still_get_their_limits(self):
        config = customers()
        config["customers"]["c4821"]["discount_percent"] = 100
        config["customers"]["c4821"]["users"]["bt82"].pop("rates")
        cli.sync_prices(self.ledger, config, RATES, T0, self.say)
        real = cli.qos_usage
        self.addCleanup(setattr, cli, "qos_usage", real)
        cli.qos_usage = lambda: {"cust-c4821": (None, 0), "cust-c5000": (None, 0)}
        with self.assertRaises(billing.BillingError) as e:
            cli.sync_slurm_limits(self.ledger, config, RATES, T0, self.say)
        self.assertIn("c4821", str(e.exception))
        self.assertTrue(any(a[4] == "cust-c5000" for a in self.slurm if a[:4] == ("sacctmgr", "-i", "modify", "qos")),
                        "c5000's limit was still set")


if __name__ == "__main__":
    unittest.main()
