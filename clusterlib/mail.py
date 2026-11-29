"""Sending mail from the head node (SOP-172): alerts and the weekly test results, through the local postfix,
which relays them through Google Workspace (role mail). /etc/cluster/mail.conf says where they go and whether
mail is on (it's off until the app password is in place). No network in here: it hands the message to
sendmail, so it has code tests."""

import subprocess

MAIL_CONF = "/etc/cluster/mail.conf"


def settings(path=MAIL_CONF):
    """{"MAIL_TO": ..., "MAIL_FROM": ..., "MAIL_ON": "yes"|"no"}, or {} if mail isn't set up at all."""
    out = {}
    try:
        with open(path) as f:
            for line in f:
                if "=" in line and not line.lstrip().startswith("#"):
                    key, value = line.strip().split("=", 1)
                    out[key] = value
    except OSError:
        pass
    return out


def message(to, subject, body):
    return f"To: {to}\nSubject: [cluster] {subject}\n\n{body.rstrip()}\n"


def send(subject, body, path=MAIL_CONF, sendmail="/usr/sbin/sendmail"):
    """Send to MAIL_TO. Returns (sent, why not)."""
    s = settings(path)
    if s.get("MAIL_ON") != "yes" or not s.get("MAIL_TO"):
        return False, "mail is off (no app password yet, SOP-172)" if s else "mail isn't set up (role mail)"
    r = subprocess.run([sendmail, "-t"], input=message(s["MAIL_TO"], subject, body), text=True,
                       capture_output=True)
    return (r.returncode == 0), (r.stderr.strip() or f"sendmail exited {r.returncode}")


def changed_problems(previous, current):
    """(new problems, cleared problems) between two lists of failing checks, for alerts sent only on change."""
    before, now = set(previous), set(current)
    return sorted(now - before), sorted(before - now)
