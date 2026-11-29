"""SOP-172: mail from the head node. Postfix sends only through the relay, encrypted, and only for root, slurm
and the head admin: customers can't use the cluster to send mail. Slurm's job emails go only to the address
we have for the job's user, whatever --mail-user says. Whether mail is on depends on the app password.
"""

import os
import re
import shlex
import unittest
import uuid

import yaml

from helpers import REPO, head, run, var, wait_until

HEAD = head()
with open(os.path.join(REPO, "config", "customers.yml")) as f:
    CUSTOMERS = yaml.safe_load(f)["customers"]
EMAIL = {name: u["email"] for c in CUSTOMERS.values() for name, u in (c.get("users") or {}).items()}


def postconf(key):
    return run(HEAD, f"postconf -h {key}").stdout.strip()


class Postfix(unittest.TestCase):
    def test_running_with_no_smtp_listener(self):
        # Mail goes in only through the sendmail command; an SMTP port, even on localhost, would let any local
        # user relay through our account.
        self.assertEqual(run(HEAD, "systemctl is-active postfix").stdout.strip(), "active")
        self.assertEqual(run(HEAD, "sudo ss -ltnH 'sport = :25'").stdout.strip(), "")
        self.assertEqual(postconf("inet_interfaces"), "loopback-only")

    def test_through_the_relay_encrypted_as_the_sending_account(self):
        host, port = var(HEAD, "mail_relay").split(":")
        self.assertEqual(postconf("relayhost"), f"[{host}]:{port}")
        self.assertEqual(postconf("smtp_tls_security_level"), "encrypt")
        self.assertEqual(postconf("smtp_sasl_auth_enable"), "yes")
        self.assertEqual(postconf("sender_canonical_maps"), f"static:{var(HEAD, 'mail_from')}")

    def test_customers_cant_send_mail(self):
        allowed = {u.strip() for u in postconf("authorized_submit_users").split(",")}
        self.assertEqual(allowed, {"root", "slurm", var(HEAD, "head_admin")})
        r = run(HEAD, "sudo -u zz01 bash -c 'echo test | /usr/sbin/sendmail someone@example.com'")
        self.assertNotEqual(r.returncode, 0, "a customer could send mail")
        self.assertIn("not allowed", r.stdout + r.stderr)

    def test_the_relay_password_is_root_only_and_never_in_the_repo(self):
        if run(HEAD, "sudo test -e /etc/postfix/sasl_passwd").returncode == 0:
            self.assertEqual(run(HEAD, "sudo stat -c '%U %a' /etc/postfix/sasl_passwd").stdout.strip(), "root 600")
        self.assertEqual(run(HEAD, f"git -C {REPO} grep -l 'sasl_passwd' -- config || true").stdout.strip(), "")

    def test_mail_is_on_exactly_when_the_app_password_is_there(self):
        has_password = run(HEAD, "sudo test -s /etc/cluster/secrets/smtp-password").returncode == 0
        conf = run(HEAD, "cat /etc/cluster/mail.conf").stdout
        self.assertIn(f"MAIL_ON={'yes' if has_password else 'no'}", conf)
        self.assertIn(f"MAIL_TO={var(HEAD, 'mail_to')}", conf)


def mail_log_since(since):
    return run(HEAD, f"sudo journalctl --since '{since}' -t postfix/qmgr -t postfix/cleanup -t postfix/smtp "
                     f"-t postfix/local -t postfix/pickup -t postfix/bounce --no-pager -o cat").stdout


class JobEmails(unittest.TestCase):
    """The routing is tested with mail switched on for this test only (a settings file of its own, passed as
    CLUSTER_MAIL_CONF, which slurmctld never sets): with mail off the script rightly does nothing at all. The
    test messages it makes are removed from the queue afterwards."""

    def setUp(self):
        self.since = run(HEAD, "date '+%Y-%m-%d %H:%M:%S'").stdout.strip()
        self.conf = f"/tmp/cluster-test-mail-{uuid.uuid4().hex[:8]}.conf"
        run(HEAD, f"printf 'MAIL_ON=yes\\nMAIL_TO=nobody@localhost\\n' > {self.conf} && chmod 644 {self.conf}")
        self.addCleanup(self.cleanup)

    def cleanup(self):
        run(HEAD, f"rm -f {self.conf}")
        # This test's messages and their bounces, by queue ID from the log; nothing else in the queue is touched.
        ids = set(re.findall(r"^([0-9A-F]{8,}):", mail_log_since(self.since), re.M))
        for qid in ids:
            run(HEAD, f"sudo postsuper -d {qid} 2>/dev/null")

    def mailprog(self, user, args, extra=""):
        return run(HEAD, f"sudo -u slurm env CLUSTER_MAIL_CONF={self.conf} SLURM_JOB_USER={user} SLURM_JOB_ID=1 {extra} "
                         f"/usr/local/sbin/cluster-slurm-mail {args}")

    def test_slurm_uses_our_mailprog(self):
        out = run(HEAD, "scontrol show config").stdout
        self.assertRegex(out, r"MailProg\s*=\s*/usr/local/sbin/cluster-slurm-mail")

    def test_the_address_map_is_only_for_slurm(self):
        self.assertEqual(run(HEAD, "stat -c '%U %G %a' /etc/cluster/mail-users").stdout.strip(), "root slurm 640")
        self.assertNotEqual(run(HEAD, "sudo -u zz01 cat /etc/cluster/mail-users").returncode, 0)

    def test_a_job_email_goes_to_the_users_own_address_not_the_one_asked_for(self):
        r = self.mailprog("zz01", "-s 'Slurm Job_id=1 Ended' attacker@example.com")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(wait_until(lambda: f"<{EMAIL['zz01']}>" in mail_log_since(self.since), seconds=60),
                        mail_log_since(self.since)[-800:])
        self.assertNotIn("attacker@example.com", mail_log_since(self.since))

    def test_a_newline_in_a_job_name_adds_no_header(self):
        self.mailprog("zz01", "-s $'Slurm Job_id=1\\nBcc: attacker2@example.com' y@example.com",
                      extra="SLURM_JOB_NAME=$'x\\nBcc: attacker@example.com'")
        self.assertTrue(wait_until(lambda: f"<{EMAIL['zz01']}>" in mail_log_since(self.since), seconds=60),
                        mail_log_since(self.since)[-800:])
        self.assertNotIn("attacker", mail_log_since(self.since))

    def test_a_user_with_no_address_gets_nothing(self):
        self.mailprog("nobody-here", "-s test x@example.com")
        self.assertIn("no address for job user 'nobody-here'",
                      run(HEAD, f"sudo journalctl --since '{self.since}' -t cluster-slurm-mail --no-pager -o cat").stdout)

    def test_while_mail_is_off_nothing_is_sent_or_queued(self):
        run(HEAD, f"printf 'MAIL_ON=no\\n' > {self.conf}")
        r = self.mailprog("zz01", "-s test y@example.com")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn(EMAIL["zz01"], mail_log_since(self.since))


class Alerts(unittest.TestCase):
    def test_the_timers_are_on(self):
        for timer in ("cluster-health-alert.timer", "cluster-tests-weekly.timer"):
            with self.subTest(timer=timer):
                self.assertEqual(run(HEAD, f"systemctl is-enabled {timer}").stdout.strip(), "enabled")
                self.assertEqual(run(HEAD, f"systemctl is-active {timer}").stdout.strip(), "active")
        self.assertIn("--mail", run(HEAD, "systemctl cat cluster-tests-weekly.service").stdout)


if __name__ == "__main__":
    unittest.main()
