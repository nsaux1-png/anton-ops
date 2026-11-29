"""Tests for ./cluster health --alert's logic (SOP-172): a problem is mailed once it fails two runs in a row,
cleared once it passes two in a row, a flapping check never mails, a crash of the check itself is mailed
once, and there's a summary each day at 8."""

import datetime
import importlib.machinery
import importlib.util
import os
import tempfile
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
loader = importlib.machinery.SourceFileLoader("cluster_command", os.path.join(REPO, "cluster"))
spec = importlib.util.spec_from_loader(loader.name, loader)
cluster = importlib.util.module_from_spec(spec)
loader.exec_module(cluster)

MORNING = datetime.datetime(2026, 11, 29, 7, 0)


def results(*failing):
    return [("anton", "disk /", "disk /" not in failing, "97%"),
            ("douglas1", "GPUs", "GPUs" not in failing, "9 of 10")]


class Alerts(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.state = mock.patch.object(cluster, "ALERT_STATE", os.path.join(self.dir, "state.json"))
        self.state.start()
        self.addCleanup(self.state.stop)
        self.sent = []
        self.send = mock.patch("clusterlib.mail.send", side_effect=lambda s, b: (self.sent.append(s) or (True, "")))
        self.send.start()
        self.addCleanup(self.send.stop)
        self.logger = mock.patch.object(cluster.subprocess, "run")
        self.logger.start()
        self.addCleanup(self.logger.stop)

    def tick(self, *failing, when=MORNING):
        return cluster.health_alert(results(*failing), ["summary"], now=when)

    def test_a_problem_is_mailed_once_it_fails_twice_and_cleared_once_it_passes_twice(self):
        self.tick("disk /")
        self.assertEqual(self.sent, [], "one failing run isn't enough")
        self.tick("disk /")
        self.assertEqual(len(self.sent), 1)
        self.assertIn("anton: disk /", self.sent[0])
        self.tick("disk /")
        self.assertEqual(len(self.sent), 1, "still failing: no new mail")
        self.tick()
        self.assertEqual(len(self.sent), 1, "one passing run isn't enough")
        self.tick()
        self.assertEqual(len(self.sent), 2)
        self.assertTrue(self.sent[1].startswith("cleared: anton: disk /"))

    def test_a_check_failing_every_other_run_is_reported_once_it_has_failed_4_of_8(self):
        for i in range(6):
            self.tick(*(["GPUs"] if i % 2 else []))
        self.assertEqual(self.sent, [], "3 failures in 6 runs: not yet")
        self.tick()
        self.tick("GPUs")
        self.assertEqual(len(self.sent), 1, "the 4th failure in 8 runs")
        self.assertIn("douglas1: GPUs", self.sent[0])

    def test_a_single_blip_never_mails(self):
        self.tick("GPUs")
        for _ in range(5):
            self.tick()
        self.assertEqual(self.sent, [])

    def test_a_daily_summary_at_8_once_a_day(self):
        eight = MORNING.replace(hour=8)
        self.tick(when=eight)
        self.tick(when=eight + datetime.timedelta(minutes=15))
        self.assertEqual(self.sent, ["daily: all OK"])
        self.tick(when=eight + datetime.timedelta(days=1))
        self.assertEqual(self.sent, ["daily: all OK", "daily: all OK"])

    def test_nothing_is_lost_when_mail_is_off(self):
        self.send.stop()
        with mock.patch("clusterlib.mail.send", return_value=(False, "mail is off")):
            self.tick("disk /")
            self.tick("disk /")
        self.send.start()
        self.tick("disk /")
        self.assertEqual(len(self.sent), 1, "reported once mail works")

    def test_a_crash_of_the_check_is_mailed_once(self):
        cluster.health_check_crashed("Traceback: ssh timed out")
        cluster.health_check_crashed("Traceback: ssh timed out")
        self.assertEqual(self.sent, ["the health check itself failed"])


if __name__ == "__main__":
    unittest.main()
