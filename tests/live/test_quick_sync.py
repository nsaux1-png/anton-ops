"""SOP-210: the quick sync on the real machines. ./cluster user set, user key, user suspend|resume|remove and
customer set commit customers.yml and then run it (ansible/sync.yml) instead of three Ansible passes over every
account role; ./cluster sync runs it on its own.

Each test changes test customer c0002 and its users zz03 and zz06 on the machines with ./cluster sync
--test-customers-file (a customers.yml that differs from the commit only in test customers, so nothing is
committed), checks every place the change must reach (Slurm, slurmctld's own view, key files, logins, shells and
expiry, /scratch and storage limits, job-email addresses, billing's prices and credit limit), then syncs from the
commit again and checks that everything is exactly as before. Two more checks: a full preview (./cluster apply
--tags accounts --dry-run) finds nothing left to change, with the test settings and after; and the real commands,
end to end, with a commit each way. Every sync must take under QUICK_SECONDS.

Run only in the test suite (./cluster test), never by the commands themselves.
"""

import datetime
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
import unittest

import yaml

from helpers import REPO, head, hosts, run, ssh_login

sys.path.insert(0, REPO)
from clusterlib import billing, config as cfg   # noqa: E402

HEAD = head()
MACHINES = hosts()
SCRATCH_NODES = hosts("compute")
CODE, USER, OTHER = "c0002", "zz03", "zz06"
QUICK_SECONDS = 60              # each quick sync; ./cluster apply --tags accounts took ~500 s (2026-12-28)
CLUSTER = os.path.join(REPO, "cluster")
KIB_PER_GIB = 1024 * 1024


def committed_text():
    with open(os.path.join(REPO, "config", "customers.yml")) as f:
        return f.read()


def uids():
    with open(os.path.join(REPO, "config", "uids.yml")) as f:
        return yaml.safe_load(f)


def cluster(*args, timeout=1200):
    """./cluster as the admin running the tests (its own run log, like any run). (result, seconds)."""
    started = time.time()
    r = subprocess.run([CLUSTER, *args], capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    return r, time.time() - started


# --- what the machines have -------------------------------------------------------------------------

def assoc(user, account=CODE):
    out = run(HEAD, f"sacctmgr -nP show assoc cluster=main account={account} user={user} "
                    f"format=grptres,maxtresperjob,maxsubmitjobs,maxjobs,maxwall").stdout.strip()
    grptres, maxtres, maxsubmit, maxjobs, maxwall = out.split("|")
    return {"gpus": grptres, "gpus_per_job": maxtres, "queued": maxsubmit, "running": maxjobs, "wall": maxwall}


def company(account=CODE):
    rows = run(HEAD, f"sacctmgr -nP show assoc cluster=main account={account} "
                     f"format=user,grptres,grpsubmitjobs,grpjobs").stdout.splitlines()
    [row] = [r for r in rows if r.startswith("|")]
    _, grptres, grpsubmit, grpjobs = row.split("|")
    return {"gpus": grptres, "queued": grpsubmit, "running": grpjobs}


def slurmctld_view(user, account=CODE):
    """What slurmctld itself enforces now (its association manager), not just what's in the database."""
    text = run(HEAD, f"scontrol show assoc_mgr users={user} accounts={account} flags=assoc").stdout
    block = text.split(f"UserName={user}(")[1]
    out = {}
    for key, pattern in (("gpus", r"GrpTRES=.*?gres/gpu=([^(,]+)\("), ("gpus_per_job", r"MaxTRESPJ=gres/gpu=(\d+)"),
                         ("queued", r"MaxSubmitJobs=(\d+)\("), ("running", r"MaxJobs=(\d*)"),
                         ("minutes", r"MaxWallPJ=(\d*)")):
        m = re.search(pattern, block)
        out[key] = m.group(1) if m else None
    return out


def scratch_gib(node, user):
    report = run(node, "sudo xfs_quota -x -c 'report -u -b -N' /scratch").stdout
    for line in report.splitlines():
        parts = line.split()
        if parts and parts[0] == user:
            return int(parts[3]) / KIB_PER_GIB
    return None


def storage_gib(code=CODE):
    gid = uids()["groups"][code]
    found = {}
    for kind in ("g", "p"):
        out = run(HEAD, f"sudo xfs_quota -x -c 'report -{kind} -b -N -n' /raiddrive").stdout
        for line in out.splitlines():
            parts = line.split()
            if parts and parts[0] == f"#{gid}":
                found[kind] = int(parts[3]) / KIB_PER_GIB
    return found


def key_file(host, user):
    r = run(host, f"sudo cat /etc/ssh/authorized_keys/{user}")
    return r.stdout if r.returncode == 0 else None


def login_account(host, user):
    passwd = run(host, f"getent passwd {user}").stdout.strip().split(":")
    shadow = run(host, f"sudo getent shadow {user}").stdout.strip().split(":")
    return {"gecos": passwd[4], "shell": passwd[6], "expiry": shadow[7]}


def mail_users():
    return dict(line.split(" ", 1) for line in run(HEAD, "sudo cat /etc/cluster/mail-users").stdout.splitlines()
                if " " in line)


def billing_config():
    return run(HEAD, "sudo cat /etc/cluster/config/customers.yml").stdout


def credit_limit(code=CODE):
    return run(HEAD, f"sacctmgr -nP show qos cust-{code} format=grptresmins").stdout.strip()


def latest_prices(user, key=None):
    """The prices the user sees for themselves (prices --json, over a real login), newest first."""
    r = ssh_login(user, "prices --json", key_file=key)
    if r.returncode != 0:
        raise AssertionError(f"prices --json as {user}: {r.stderr}")
    return json.loads(r.stdout)[-1]["prices"]


def expected_prices(text, user):
    config = yaml.safe_load(text)
    with open(os.path.join(REPO, "config", "rates.yml")) as f:
        rates = yaml.safe_load(f)
    code, u = cfg.find_user(config, user)
    defaults = billing.default_prices_at(rates, datetime.date.today())
    return json.loads(json.dumps(billing.customer_prices(defaults, config["customers"][code], u)))


def state():
    """Everything the quick sync manages for c0002, zz03 and zz06, on every machine."""
    return {
        "assoc": {u: assoc(u) for u in (USER, OTHER)},
        "slurmctld": {u: slurmctld_view(u) for u in (USER, OTHER)},
        "company": company(),
        "scratch": {(n, u): scratch_gib(n, u) for n in SCRATCH_NODES for u in (USER, OTHER)},
        "storage": storage_gib(),
        "keys": {(h, u): key_file(h, u) for h in MACHINES for u in (USER, OTHER)},
        "accounts": {(h, u): login_account(h, u) for h in MACHINES for u in (USER, OTHER)},
        "mail": {u: mail_users().get(u) for u in (USER, OTHER)},
        "billing_config": billing_config(),
        "credit_limit": credit_limit(),
        "prices": {u: latest_prices(u) for u in (USER, OTHER)},
    }


# --- test settings ----------------------------------------------------------------------------------

def edited(*changes, text=None):
    """customers.yml as committed, with ("user"|"customer", who, field, value) changes."""
    text = committed_text() if text is None else text
    for kind, who, field, value in changes:
        text = (cfg.set_user_field_text if kind == "user" else cfg.set_customer_field_text)(text, who, field, value)
    return text


def with_keys(text, user, keys):
    """A test user with ssh_keys (one per device, like a real user's) instead of their generated key file."""
    lines = text.splitlines(True)
    start = next(i for i, line in enumerate(lines) if line == f"      {user}:\n")
    end = next((i for i in range(start + 1, len(lines)) if lines[i].strip() and not lines[i].startswith("        ")),
               len(lines))
    lines = [line for i, line in enumerate(lines) if not (start < i < end and line.startswith("        ssh_key_file:"))]
    text = "".join(lines)
    for key in keys:
        text = cfg.add_user_key_text(text, user, key)
    return text


def new_key(folder, name):
    path = os.path.join(folder, name)
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", f"{name}@quick-sync-test", "-f", path],
                   check=True)
    with open(path + ".pub") as f:
        return path, f.read().strip()


def changes_in(output):
    """The tasks a preview would change, with their diffs, from ./cluster apply --dry-run's output."""
    keep, task = [], ""
    for line in output.splitlines():
        if line.startswith("TASK ["):
            task = line
        elif line.startswith(("changed:", "--- ", "+++ ", "+", "-")) and not line.startswith("---check"):
            if task:
                keep.append(task)
                task = ""
            keep.append(line)
    return "\n".join(keep)[-4000:]


def setUpModule():
    if subprocess.run(["git", "-C", REPO, "status", "--porcelain"], capture_output=True, text=True).stdout:
        raise unittest.SkipTest("the repo has uncommitted changes, and ./cluster sync runs only from a commit")
    r, _ = cluster("sync", "--yes")
    if r.returncode != 0:
        raise AssertionError(f"the machines don't take a quick sync from the commit to start with:\n{r.stdout}")


def tearDownModule():
    r, _ = cluster("sync", "--yes")
    if r.returncode != 0:
        raise AssertionError(f"couldn't put the machines back with ./cluster sync --yes:\n{r.stdout}")


class QuickSync(unittest.TestCase):
    def setUp(self):
        self.before = state()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.put_back)

    def put_back(self):
        r, seconds = cluster("sync", "--yes")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertLess(seconds, QUICK_SECONDS, r.stdout)
        after = state()
        for key in self.before:
            self.assertEqual(after[key], self.before[key], f"{key} isn't as it was before the test")

    def sync_with(self, text):
        path = os.path.join(self.tmp.name, "customers.yml")
        with open(path, "w") as f:
            f.write(text)
        r, seconds = cluster("sync", "--yes", "--test-customers-file", path)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertLess(seconds, QUICK_SECONDS, f"the quick sync took {seconds:.0f} s:\n{r.stdout}")
        self.assertIn("-- Test run: customers.yml from", r.stdout)
        self.assertEqual(billing_config(), text, "billing's copy is the file that was synced")
        return r, path

    # --- each kind of change -------------------------------------------------------------------------

    def test_nothing_to_change_is_quick_and_says_so(self):
        r, seconds = cluster("sync", "--yes")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertRegex(r.stdout, r"Done in \d+ s: the machines match commit [0-9a-f]+ \(\d+ changes?\)")
        self.assertLess(seconds, QUICK_SECONDS)
        # The one thing that may change with nothing edited: a company's credit limit on the head node, which
        # moves while its jobs run (cluster-billing sync, which the hourly run repeats).
        recap = dict(re.findall(r"^(\S+)\s+: ok=\d+\s+changed=(\d+)", r.stdout, re.M))
        self.assertLessEqual(int(recap.pop(HEAD)), 1, r.stdout)
        self.assertEqual(set(recap.values()), {"0"}, r.stdout)
        r, _ = cluster("sync", "--dry-run")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("Nothing to change.", r.stdout)

    def test_a_users_limits(self):
        self.sync_with(edited(("user", USER, "max_gpus", 3), ("user", USER, "max_queued_jobs", 7),
                              ("user", USER, "max_running_jobs", 4), ("user", USER, "max_job_days", 2)))
        self.assertEqual(assoc(USER), {"gpus": "gres/gpu=3", "gpus_per_job": "gres/gpu=3", "queued": "7",
                                       "running": "4", "wall": "2-00:00:00"})
        self.assertEqual(slurmctld_view(USER), {"gpus": "3", "gpus_per_job": "3", "queued": "7", "running": "4",
                                                "minutes": str(2 * 24 * 60)})
        for node in SCRATCH_NODES:
            self.assertEqual(scratch_gib(node, USER), 3 * 350, node)
        self.assertEqual(assoc(OTHER), self.before["assoc"][OTHER], "nobody else changed")

    def test_a_companys_limits_and_totals(self):
        self.sync_with(edited(("customer", CODE, "company_max_gpus", 3), ("customer", CODE, "company_max_queued_jobs", 50),
                              ("customer", CODE, "company_max_running_jobs", 5), ("customer", CODE, "max_job_days", 2)))
        self.assertEqual(company(), {"gpus": "gres/gpu=3", "queued": "50", "running": "5"})
        self.assertEqual(assoc(USER)["wall"], "2-00:00:00", "zz03 takes the company's job length")
        self.assertEqual(assoc(OTHER)["wall"], "1-00:00:00", "zz06 keeps its own")
        for node in SCRATCH_NODES:
            self.assertEqual(scratch_gib(node, USER), 3 * 350, "4 GPUs of its own, but the company holds 3")
            self.assertEqual(scratch_gib(node, OTHER), 3 * 350, "10 of its own, the company's 3")

    def test_a_storage_limit(self):
        self.assertEqual(self.before["storage"], {"g": 1, "p": 1})
        self.sync_with(edited(("customer", CODE, "storage_gb", 3)))
        self.assertEqual(storage_gib(), {"g": 3, "p": 3})
        size = run(HEAD, f"sudo -u {USER} df -BM --output=size /cluster/home/{USER} | tail -1").stdout.strip()
        self.assertEqual(size, f"{3 * 1024}M", "df in their folder shows the new limit")

    def test_prices_and_the_credit_limit(self):
        text = edited(("customer", CODE, "discount_percent", 50), ("user", USER, "discount_percent", 10))
        self.sync_with(text)
        mine, theirs = latest_prices(USER), latest_prices(OTHER)
        self.assertEqual(mine, expected_prices(text, USER))
        self.assertEqual(theirs, expected_prices(text, OTHER))
        default = expected_prices(committed_text(), OTHER)
        for model, price in default["gpu_hour"].items():
            self.assertEqual(theirs["gpu_hour"][model], price * 50 // 100, "the company's discount")
            self.assertEqual(mine["gpu_hour"][model], (price * 50 // 100) * 90 // 100, "and the user's on top")
        # Cheaper GPU-hours: the same credit buys more billing-minutes, so Slurm's credit limit goes up.
        limit = lambda s: int(s.split("billing=")[1])
        self.assertGreater(limit(credit_limit()), limit(self.before["credit_limit"]))

    def test_email_role_and_name(self):
        text = edited(("user", USER, "email", "test-zz03-renamed@localhost"), ("user", USER, "role", "manager"),
                      ("user", USER, "name", "Test user 3 (renamed)"))
        self.assertNotIn(f"Statement for {CODE}", ssh_login(USER, "credits").stdout)
        self.sync_with(text)
        self.assertEqual(mail_users()[USER], "test-zz03-renamed@localhost")
        self.assertIn(f"Statement for {CODE}", ssh_login(USER, "credits").stdout, "a manager sees the statement")
        for host in MACHINES:
            self.assertEqual(login_account(host, USER)["gecos"], "", "names never go on the machines")

    def test_suspend_remove_and_resume(self):
        for status in ("suspended", "removed"):
            with self.subTest(status=status):
                self.sync_with(edited(("user", USER, "status", status)))
                for host in MACHINES:
                    self.assertIsNone(key_file(host, USER), host)
                    account = login_account(host, USER)
                    self.assertEqual((account["shell"], account["expiry"]), ("/sbin/nologin", "1"), host)
                self.assertNotEqual(ssh_login(USER, "true").returncode, 0, "no login")
                job = run(HEAD, f"sudo -u {USER} sbatch --hold --parsable --gpus=1 --time=1 --job-name=cluster-test "
                                f"--output=/dev/null --wrap true")
                if job.returncode == 0:
                    run(HEAD, f"sudo scancel {job.stdout.strip().split(';')[0]}")
                self.assertNotEqual(job.returncode, 0, "no jobs")
                self.assertIn("policy", job.stderr.lower())
                self.assertEqual((assoc(USER)["queued"], assoc(USER)["running"]), ("0", "0"))
                self.assertNotIn(USER, mail_users())
                for node in SCRATCH_NODES:   # (state() logs in as zz03 for its prices, which it can't now)
                    self.assertEqual(scratch_gib(node, USER), self.before["scratch"][(node, USER)],
                                     "a suspended user's /scratch limit stays")
                self.put_back()
                # Back as before: a real login and a job.
                r = ssh_login(USER, "id -un")
                self.assertEqual((r.returncode, r.stdout.strip()), (0, USER), r.stderr)
                job = run(HEAD, f"sudo -u {USER} sbatch --hold --parsable --gpus=1 --time=1 --job-name=cluster-test "
                                f"--output=/dev/null --wrap true")
                self.assertEqual(job.returncode, 0, job.stderr)
                run(HEAD, f"sudo scancel {job.stdout.strip().split(';')[0]}")

    def test_keys_added_and_removed(self):
        laptop, laptop_pub = new_key(self.tmp.name, "laptop")
        phone, phone_pub = new_key(self.tmp.name, "phone")
        self.sync_with(with_keys(committed_text(), USER, [laptop_pub, phone_pub]))
        for host in MACHINES:
            self.assertEqual(key_file(host, USER), f"{laptop_pub}\n{phone_pub}\n", host)
        for key in (laptop, phone):
            r = ssh_login(USER, "id -un", key_file=key)
            self.assertEqual((r.returncode, r.stdout.strip()), (0, USER), r.stderr)
        self.assertNotEqual(ssh_login(USER, "true").returncode, 0, "its old key no longer works")
        self.sync_with(with_keys(committed_text(), USER, [phone_pub]))
        self.assertNotEqual(ssh_login(USER, "true", key_file=laptop).returncode, 0, "a removed key stops working")
        self.assertEqual(ssh_login(USER, "id -un", key_file=phone).returncode, 0)
        self.put_back()
        self.assertEqual(ssh_login(USER, "id -un").returncode, 0, "the old key works again")
        self.assertNotEqual(ssh_login(USER, "true", key_file=phone).returncode, 0)

    # --- the quick sync and a full apply agree ------------------------------------------------------

    def test_a_full_preview_finds_nothing_left_to_change(self):
        # First the commit as it is: anything a full apply would change now (code not installed yet, say) isn't
        # the quick sync's doing, and would hide what this test looks for.
        r, _ = cluster("apply", "--tags", "accounts", "--dry-run")
        self.assertEqual(r.returncode, 0, r.stdout[-3000:])
        if "Nothing to change." not in r.stdout:
            self.fail("before the test, the machines already differ from the commit (not the quick sync's doing): "
                      "./cluster apply --tags accounts first. The preview:\n" + changes_in(r.stdout))
        _, phone_pub = new_key(self.tmp.name, "phone")
        text = edited(("user", USER, "max_gpus", 3), ("user", USER, "max_running_jobs", 4),
                      ("user", USER, "email", "test-zz03-renamed@localhost"), ("user", USER, "role", "manager"),
                      ("user", USER, "discount_percent", 10), ("user", OTHER, "status", "suspended"),
                      ("customer", CODE, "company_max_gpus", 3), ("customer", CODE, "storage_gb", 2),
                      ("customer", CODE, "discount_percent", 20), ("customer", CODE, "max_job_days", 3),
                      text=with_keys(committed_text(), USER, [phone_pub]))
        _, path = self.sync_with(text)
        r, _ = cluster("apply", "--tags", "accounts", "--dry-run", "--test-customers-file", path)
        self.assertEqual(r.returncode, 0, r.stdout[-3000:])
        self.assertIn("Nothing to change.", r.stdout, "after the quick sync, a full apply would still change:\n"
                      + changes_in(r.stdout))
        # Putting it back is the same quick sync from the commit; put_back() checks that everything is as before.

    # --- the real commands, end to end ---------------------------------------------------------------

    def test_the_real_commands_commit_and_sync(self):
        before_text = committed_text()
        original = yaml.safe_load(before_text)["customers"][CODE]["users"][OTHER]["max_queued_jobs"]
        try:
            r, seconds = cluster("user", "set", OTHER, "max_queued_jobs", str(original + 1), "--yes")
            self.assertEqual(r.returncode, 0, r.stdout)
            self.assertLess(seconds, QUICK_SECONDS, f"user set took {seconds:.0f} s, commit and push included")
            self.assertEqual(assoc(OTHER)["queued"], str(original + 1))
            self.assertEqual(slurmctld_view(OTHER)["queued"], str(original + 1))
            head_message = subprocess.run(["git", "-C", REPO, "log", "-1", "--format=%s"], capture_output=True,
                                          text=True).stdout.strip()
            self.assertEqual(head_message, f"Set {OTHER} max_queued_jobs")
        finally:
            r, seconds = cluster("user", "set", OTHER, "max_queued_jobs", str(original), "--yes")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertLess(seconds, QUICK_SECONDS)
        self.assertEqual(assoc(OTHER)["queued"], str(original))
        self.assertEqual(committed_text(), before_text, "customers.yml is back as it was, to the byte")
        self.assertEqual(subprocess.run(["git", "-C", REPO, "status", "--porcelain"], capture_output=True,
                                        text=True).stdout, "")


if __name__ == "__main__":
    unittest.main()
