"""SOP-210: making a new customer and user with the quick sync, on the real machines. ./cluster customer add and
user add commit customers.yml, give out IDs, then run the quick sync (ansible/sync.yml), which must make
everything an account needs.

Usernames and IDs are never reused, so this can't add a new account every week. Instead it uses test customer
c0004 and its user zz07 (made by the real commands on 2026-12-28): it takes them off the machines entirely, as if
they'd never been made, checks they're gone, makes them again with ./cluster sync, and checks every part came
back exactly as before, that zz07 can log in and submit a job, and that a full preview (./cluster apply --tags
accounts --dry-run) finds nothing left to change. If a run stops halfway, the next sync or apply makes them
again. Not taken off: sshd's rule naming the group (editing sshd's settings in a test isn't worth the risk; a
new customer's place in it is checked by the real customer add, and by the full preview) and billing's ledger.

Run only in the test suite (./cluster test), never by the commands themselves.
"""

import os
import shlex
import subprocess
import time
import unittest

import yaml

from helpers import REPO, head, hosts, run, ssh_login

HEAD = head()
MACHINES = hosts()
SCRATCH_NODES = hosts("compute")
LOGIN_NODES = hosts("login_nodes")
CODE, USER = "c0004", "zz07"
QUICK_SECONDS = 60
CLUSTER = os.path.join(REPO, "cluster")

with open(os.path.join(REPO, "config", "customers.yml")) as f:
    CONFIG = yaml.safe_load(f)
with open(os.path.join(REPO, "config", "uids.yml")) as f:
    UIDS = yaml.safe_load(f)
GID = UIDS["groups"].get(CODE)
UID = UIDS["users"].get(USER)


def cluster(*args, timeout=1200):
    started = time.time()
    r = subprocess.run([CLUSTER, *args], capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    return r, time.time() - started


def sh(host, command):
    r = run(host, command)
    return r.stdout.strip() if r.returncode == 0 else None


def state():
    """Everything the machines hold for c0004 and zz07."""
    home, project = f"/raiddrive/cluster/home/{USER}", f"/raiddrive/cluster/projects/{CODE}"
    s = {}
    for host in MACHINES:
        s[host, "passwd"] = sh(host, f"getent passwd {USER}")
        s[host, "group"] = sh(host, f"getent group {CODE}")
        s[host, "shadow"] = sh(host, f"sudo getent shadow {USER} | cut -d: -f1,2,8")
        s[host, "key file"] = sh(host, f"sudo stat -c '%a %U:%G' /etc/ssh/authorized_keys/{USER} && "
                                       f"sudo cat /etc/ssh/authorized_keys/{USER}")
        s[host, "sub-IDs"] = sh(host, f"grep -h '^{USER}:' /etc/subuid /etc/subgid || true")
    s["home"] = sh(HEAD, f"sudo stat -c '%a %U:%G' {home} && sudo ls -A {home} | grep -v '^.tmp$' && "
                         f"sudo readlink {home}/AGENTS.md && sudo stat -c '%n %a %U:%G' {home}/.bashrc "
                         f"{home}/.bash_profile {home}/.bash_logout")
    s["project"] = sh(HEAD, f"sudo stat -c '%a %U:%G' {project}")
    s["project IDs"] = sh(HEAD, f"sudo xfs_io -c lsproj {home} && sudo xfs_io -c lsproj {project}")
    s["storage limits"] = sh(HEAD, f"for k in g p; do sudo xfs_quota -x -c \"report -$k -b -N -n\" /raiddrive "
                                   f"| awk '$1 == \"#{GID}\" {{print $4}}'; done")
    for host in LOGIN_NODES:
        s[host, "login limits"] = sh(host, f"sudo cat /etc/systemd/system/user-{UID}.slice.d/50-cluster-login.conf")
    for node in SCRATCH_NODES:
        s[node, "scratch"] = sh(node, f"sudo xfs_quota -x -c 'report -u -b -N -n' /scratch | awk '$1 == \"#{UID}\" "
                                      f"{{print $4}}'")
    s["slurm account"] = sh(HEAD, f"sacctmgr -nP show assoc cluster=main account={CODE} "
                                  f"format=user,grptres,maxtresperjob,maxsubmitjobs,maxjobs,maxwall,qos,defaultqos")
    s["credit qos"] = sh(HEAD, f"sacctmgr -nP show qos cust-{CODE} format=name,flags")
    s["job emails"] = sh(HEAD, f"sudo grep '^{USER} ' /etc/cluster/mail-users")
    return s


def take_off_the_machines():
    """c0004 and zz07 off every machine, as if never made. Guarded: only this test customer and user."""
    c = CONFIG["customers"][CODE]
    assert c.get("test") is True and list(c.get("users") or {}) == [USER] and GID and UID, "not the test account"
    run(HEAD, f"sudo scancel -u {USER}")
    for cmd in (f"sacctmgr -i delete user name={USER} account={CODE} cluster=main",
                f"sacctmgr -i delete account name={CODE} cluster=main",
                f"sacctmgr -i delete qos cust-{CODE}"):
        r = run(HEAD, f"sudo {cmd}")
        assert r.returncode == 0 or "Nothing deleted" in r.stdout + r.stderr, f"{cmd}: {r.stdout}{r.stderr}"
    for host in MACHINES:
        for cmd in (f"pkill -u {USER} || true", f"userdel {USER}", f"groupdel {CODE}",
                    f"rm -f /etc/ssh/authorized_keys/{USER} /var/spool/mail/{USER}"):
            r = run(host, f"sudo {cmd}")
            assert r.returncode == 0, f"{host}: {cmd}: {r.stderr}"
    for node in SCRATCH_NODES:
        run(node, f"sudo xfs_quota -x -c 'limit -u bhard=0 {UID}' /scratch")
    for host in LOGIN_NODES:
        run(host, f"sudo rm -rf /etc/systemd/system/user-{UID}.slice.d && sudo systemctl daemon-reload")
    for cmd in (f"rm -rf --one-file-system /raiddrive/cluster/home/{USER} /raiddrive/cluster/projects/{CODE}",
                f"xfs_quota -x -c 'limit -g bhard=0 {GID}' /raiddrive",
                f"xfs_quota -x -c 'limit -p bhard=0 {GID}' /raiddrive",
                f"sed -i '/^{USER} /d' /etc/cluster/mail-users"):
        r = run(HEAD, f"sudo {cmd}")
        assert r.returncode == 0, f"{cmd}: {r.stderr}"


def setUpModule():
    if CODE not in CONFIG["customers"] or USER not in (CONFIG["customers"][CODE].get("users") or {}):
        raise AssertionError(f"{USER} of {CODE} isn't in customers.yml (SOP-210: made 2026-12-28 for this test)")
    if subprocess.run(["git", "-C", REPO, "status", "--porcelain"], capture_output=True, text=True).stdout:
        raise unittest.SkipTest("the repo has uncommitted changes, and ./cluster sync runs only from a commit")


def tearDownModule():
    r, _ = cluster("sync", "--yes")         # whatever happened, the account is made again
    if r.returncode != 0:
        raise AssertionError(f"./cluster sync --yes failed after the test:\n{r.stdout[-3000:]}")


class QuickAdd(unittest.TestCase):
    def test_a_customer_and_user_made_again_from_nothing(self):
        r, _ = cluster("sync", "--yes")
        self.assertEqual(r.returncode, 0, r.stdout[-3000:])
        before = state()
        missing = {k: v for k, v in before.items() if not v and "sub-IDs" not in k}
        self.assertEqual(missing, {}, "the account isn't all there to start with")

        take_off_the_machines()
        gone = state()
        for key in before:
            with self.subTest(gone=key):
                self.assertIn(gone[key], (None, "", "0", "0\n0"), "still there after taking it off")
        self.assertNotEqual(ssh_login(USER, "true").returncode, 0)

        r, seconds = cluster("sync", "--yes")
        self.assertEqual(r.returncode, 0, r.stdout[-3000:])
        self.assertLess(seconds, QUICK_SECONDS, f"making the account took {seconds:.0f} s")
        after = state()
        for key in before:
            with self.subTest(made_again=key):
                self.assertEqual(after[key], before[key])

        login = ssh_login(USER, "id -un; id -gn; echo $HOME; touch /cluster/projects/c0004/cluster-test-add && echo ok")
        self.assertEqual(login.stdout.split(), [USER, CODE, f"/cluster/home/{USER}", "ok"], login.stderr)
        run(HEAD, f"sudo rm -f /raiddrive/cluster/projects/{CODE}/cluster-test-add")
        job = run(HEAD, f"sudo -u {USER} sbatch --hold --parsable --gpus=1 --time=1 --job-name=cluster-test "
                        f"--output=/dev/null --wrap true")
        self.assertEqual(job.returncode, 0, job.stderr)
        run(HEAD, f"sudo scancel {job.stdout.strip().split(';')[0]}")

        r, _ = cluster("apply", "--tags", "accounts", "--dry-run")
        self.assertEqual(r.returncode, 0, r.stdout[-3000:])
        self.assertIn("Nothing to change.", r.stdout, "a full apply would still change something:\n" + "\n".join(
            line for line in r.stdout.splitlines() if line.startswith(("TASK", "changed:", "+", "-")))[-4000:])


if __name__ == "__main__":
    unittest.main()
