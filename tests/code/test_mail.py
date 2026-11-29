"""Tests for clusterlib.mail (SOP-172): settings, the message, sending through a stand-in sendmail, and alerts
sent only when what's failing changes."""

import os
import stat
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__)))))

from clusterlib import mail   # noqa: E402


class Mail(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.conf = os.path.join(self.dir, "mail.conf")
        self.out = os.path.join(self.dir, "sent")
        self.sendmail = os.path.join(self.dir, "sendmail")
        with open(self.sendmail, "w") as f:
            f.write(f"#!/bin/bash\necho \"$@\" > {self.out}.args\ncat > {self.out}\n")
        os.chmod(self.sendmail, stat.S_IRWXU)

    def write_conf(self, on):
        with open(self.conf, "w") as f:
            f.write(f"# comment\nMAIL_TO=alerts@example.com\nMAIL_FROM=me@example.com\nMAIL_ON={on}\n")

    def test_sends_to_the_alert_address(self):
        self.write_conf("yes")
        sent, _ = mail.send("disk full", "anton: disk /: 97%", self.conf, self.sendmail)
        self.assertTrue(sent)
        with open(self.out) as f:
            text = f.read()
        self.assertTrue(text.startswith("To: alerts@example.com\nSubject: [cluster] disk full\n\n"))
        self.assertIn("anton: disk /: 97%", text)
        with open(self.out + ".args") as f:
            self.assertEqual(f.read().strip(), "-t")

    def test_off_until_the_app_password_is_there(self):
        self.write_conf("no")
        sent, why = mail.send("x", "y", self.conf, self.sendmail)
        self.assertFalse(sent)
        self.assertIn("no app password", why)
        self.assertFalse(os.path.exists(self.out))

    def test_not_set_up(self):
        sent, why = mail.send("x", "y", os.path.join(self.dir, "nothing"), self.sendmail)
        self.assertFalse(sent)
        self.assertIn("isn't set up", why)

    def test_alerts_only_on_change(self):
        self.assertEqual(mail.changed_problems({}, {"anton: disk /": "97%"}), (["anton: disk /"], []))
        self.assertEqual(mail.changed_problems({"anton: disk /": "97%"}, {"anton: disk /": "98%"}), ([], []))
        self.assertEqual(mail.changed_problems({"anton: disk /": "97%"}, {}), ([], ["anton: disk /"]))


if __name__ == "__main__":
    unittest.main()
