"""SOP-132: each job's private /tmp on the node's scratch disk, and its own /dev/shm. Run as two test users of
different customers, at the same time, the way two customers' jobs would share a node."""

import os
import re
import shlex
import unittest
import uuid

import yaml

from helpers import REPO, head, hosts, run, skip_if_waiting_for_gpus, ssh_login, var, wait_until

HEAD = head()
NODES = hosts("gpu_nodes")
A, B = "zz01", "zz03"            # customers c0001 and c0002
ONE_GPU = "zz02"                 # c0001, limited to 1 GPU: its scratch limit is one GPU's worth
with open(os.path.join(REPO, "config", "customers.yml")) as f:
    CONFIG = yaml.safe_load(f)


def as_user(user, command, timeout=600):
    return run(HEAD, f"sudo -u {user} bash -lc {shlex.quote('cd ~ && ' + command)}", timeout=timeout)


def in_job(user, command, timeout=600):
    return as_user(user, f"srun --immediate=120 --job-name=cluster-test --time=5 --gpus=1 bash -c {shlex.quote(command)}",
                   timeout=timeout)


def background_job(user, script):
    r = as_user(user, f"sbatch --parsable --job-name=cluster-test --time=10 --gpus=1 --wrap {shlex.quote(script)}")
    job = r.stdout.strip().split(";")[0]
    if not job or not wait_until(lambda: run(HEAD, f"squeue -h -j {job} -o %T").stdout.strip() == "RUNNING", 300):
        if job:
            skip_if_waiting_for_gpus(job)
        run(HEAD, f"sudo scancel {job}")
        raise AssertionError(f"background job didn't start: {r.stdout}{r.stderr}")
    return job


class ScratchDisk(unittest.TestCase):
    def test_scratch_is_the_nodes_own_disk_on_the_host_and_in_slurmd(self):
        """Checked in PID 1's and slurmd's mount namespaces: an SSH session has its own (ProtectProc), and on
        2026-10-21 /scratch was mounted only there."""
        for node in NODES:
            device = run(node, f"readlink -f {var(node, 'scratch_device')}").stdout.strip()
            for who, pid in (("host", "1"), ("slurmd", "$(pidof slurmd)")):   # pidof under sudo: our own session hides root's processes
                with self.subTest(node=node, namespace=who):
                    out = run(node, f"sudo sh -c 'nsenter -t {pid} -m findmnt -n -o SOURCE,FSTYPE /scratch'").stdout.split()
                    self.assertEqual(out, [device, "xfs"])
                self.assertIn("nofail", run(node, "findmnt -s -n -o OPTIONS /scratch").stdout,
                              "a dead scratch disk mustn't stop the node from booting")

    def test_slurm_reports_it_as_the_nodes_temporary_space(self):
        for node in NODES:
            with self.subTest(node=node):
                tmp_disk = run(HEAD, f"scontrol show node {node} | grep -o 'TmpDisk=[0-9]*'").stdout.strip()
                self.assertGreater(int(tmp_disk.split("=")[1]), 1_000_000, tmp_disk)     # MB: more than 1 TB


class PrivateTmp(unittest.TestCase):
    def test_a_jobs_tmp_is_its_own_on_the_scratch_disk(self):
        r = in_job(A, "stat -c '%U %a' /tmp; ls -A /tmp | wc -l; df --output=source /tmp | tail -1")
        self.assertEqual(r.returncode, 0, r.stderr)
        owner_mode, count, tmp_source = r.stdout.strip().splitlines()[-3:]
        self.assertEqual(owner_mode, f"{A} 700")
        self.assertEqual(count, "0", "a job's /tmp starts empty")
        # The scratch device itself: comparing with /scratch's own source would pass even with it unmounted.
        device = run(NODES[0], f"readlink -f {var(NODES[0], 'scratch_device')}").stdout.strip()
        self.assertEqual(tmp_source, device, "a job's /tmp is on the scratch disk")

    def test_two_customers_jobs_dont_see_each_others_tmp_or_shm(self):
        secret = f"cluster-test-{uuid.uuid4().hex[:8]}"
        job = background_job(A, f"echo hush > /tmp/{secret}; echo hush > /dev/shm/{secret}; sleep 300")
        try:
            r = in_job(B, f"ls -A /tmp /dev/shm; find /scratch -name '{secret}' 2>/dev/null; "
                          f"cat /scratch/slurm/*/*/{secret} 2>/dev/null; true")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertNotIn(secret, r.stdout, "another customer's job saw the file's name")
            self.assertNotIn("hush", r.stdout, "another customer's job read the file")
        finally:
            run(HEAD, f"sudo scancel {job}")

    def test_a_jobs_tmp_is_gone_when_it_ends(self):
        r = in_job(A, "echo here > /tmp/x; echo $SLURM_JOB_ID")
        job = r.stdout.strip().splitlines()[-1]
        for node in NODES:
            gone = wait_until(lambda: run(node, f"sudo find /scratch/slurm -maxdepth 1 -name '{job}*' | wc -l")
                              .stdout.strip() == "0", seconds=60)
            self.assertTrue(gone, f"job {job}'s folder is still on {node}")

    def test_big_writes_stay_off_the_system_disk(self):
        for node in NODES:
            before = int(run(node, "df --output=used / | tail -1").stdout)
            r = in_job(A, "dd if=/dev/zero of=/tmp/big bs=1M count=2048 status=none && "
                          "df --output=used / | tail -1")
            self.assertEqual(r.returncode, 0, r.stderr)
            during = int(r.stdout.split()[-1])
            self.assertLess(during - before, 500_000, "2 GB in a job's /tmp grew the system disk")   # KB


def gib_per_gpu(node):
    return int(var(node, "scratch_gib_per_gpu"))


def user_limit_gib(user, node):
    """Worked out here from the config, not by the code that sets it: GiB per GPU x the GPUs the user can
    hold at once (their limit, their company's if lower, at most the node's)."""
    for c in CONFIG["customers"].values():
        if user in (c.get("users") or {}):
            u = c["users"][user]
            own = u["max_gpus"] if "max_gpus" in u else c.get("max_gpus", CONFIG["defaults"]["max_gpus"])
            gpus = [own, int(var(node, "gpu_count"))]
            if c.get("company_max_gpus") is not None:
                gpus.append(c["company_max_gpus"])
            return gib_per_gpu(node) * min(gpus) if min(gpus) > 0 else 1
    raise KeyError(user)


def in_job_or_skip(test, user, command, gpus=1, timeout=900):
    r = as_user(user, f"srun --immediate=300 --job-name=cluster-test --time=10 --gpus={gpus} "
                      f"bash -c {shlex.quote(command)}", timeout=timeout)
    if r.returncode != 0 and re.search(r"Unable to allocate resources|Requested nodes are busy|"
                                       r"Resources|Immediate execution impossible", r.stderr):
        test.skipTest(f"no free GPU for {user} within 5 minutes (customers' jobs): {r.stderr.strip()[-200:]}")
    return r


class Limits(unittest.TestCase):
    def test_quotas_are_on_and_enforced(self):
        for node in NODES:
            with self.subTest(node=node):
                options = run(node, "findmnt -n -o OPTIONS /scratch").stdout
                self.assertIn("usrquota", options)
                self.assertIn("prjquota", options)
                state = run(node, "sudo xfs_quota -x -c state /scratch").stdout
                for kind in ("User", "Project"):
                    block = state.split(f"{kind} quota state")[1].split("quota state")[0]
                    self.assertRegex(block, r"Accounting: ON")
                    self.assertRegex(block, r"Enforcement: ON")

    def test_every_users_limit_is_their_gpus_worth(self):
        for node in NODES:
            report = run(node, "sudo xfs_quota -x -c 'report -u -b -N' /scratch").stdout
            hard = {line.split()[0]: int(line.split()[3]) for line in report.splitlines() if len(line.split()) >= 4
                    and line.split()[3].isdigit()}
            for c in CONFIG["customers"].values():
                for user in c.get("users") or {}:
                    with self.subTest(node=node, user=user):
                        self.assertEqual(hard.get(user), user_limit_gib(user, node) * 1024 * 1024)   # KiB

    def test_a_jobs_tmp_is_limited_to_its_gpus_worth(self):
        node = NODES[0]
        for user, gpus in ((ONE_GPU, 1), (A, 2)):
            with self.subTest(user=user, gpus=gpus):
                r = in_job_or_skip(self, user, "df -BG --output=size /tmp | tail -1", gpus=gpus)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(r.stdout.split()[-1], f"{gib_per_gpu(node) * gpus}G")

    def test_the_job_limit_then_the_escape_then_the_user_quota(self):
        """In one 1-GPU job of zz01, who may hold 2 GPUs: the job's limit (one GPU's worth) is below the user's
        (two), so each step shows which limit fired. XFS reports a full project as "No space left on device"
        and a full user quota as "Disk quota exceeded" (the advisor's review 4)."""
        node = NODES[0]
        job_gib, user_gib = gib_per_gpu(node), user_limit_gib(A, node)
        self.assertGreaterEqual(user_gib, 2 * job_gib, "zz01 must be allowed more than one job's worth")
        half = user_gib // 2 + 5
        script = "; ".join([
            f"fallocate -l {job_gib - 1}G /tmp/a && echo STEP1-OK",
            "fallocate -l 2G /tmp/b 2>&1 | sed 's/^/STEP2 /'",            # past the job's limit
            "rm -f /tmp/a /tmp/b",
            "chattr -p 0 /tmp 2>&1 | sed 's/^/STEP3 /'; lsattr -pd /tmp | sed 's/^/STEP3 /'",   # the escape
            f"fallocate -l {half}G /tmp/c && echo STEP4-OK",               # over the job's limit: the escape is real
            f"fallocate -l {half}G /tmp/d 2>&1 | sed 's/^/STEP5 /'",        # past the user's own quota
            "rm -f /tmp/c /tmp/d", "echo END"])
        r = in_job_or_skip(self, A, script)
        out = r.stdout
        self.assertIn("END", out, r.stderr)
        self.assertIn("STEP1-OK", out)
        self.assertRegex(out, r"STEP2 .*No space left on device", "the job's own limit didn't fire")
        self.assertRegex(out, r"STEP3 +0 \S+ /tmp", "chattr -p 0 didn't take (the escape this test needs)")
        self.assertIn("STEP4-OK", out, "past the job's limit after the escape: the user quota is what's left")
        self.assertRegex(out, r"STEP5 .*Disk quota exceeded", "the user quota didn't hold")

    def test_a_full_job_doesnt_stop_another_customers_job_writing(self):
        node = NODES[0]
        tag = uuid.uuid4().hex[:8]
        script = (f"{{ fallocate -l {gib_per_gpu(node) - 1}G /tmp/fill && echo FILLED-{tag}; }} > /tmp/report-{tag} 2>&1; "
                  f"sleep 120")
        job = None
        try:
            r = as_user(A, f"sbatch --parsable --job-name=cluster-test --time=10 --gpus=1 --output=/dev/null "
                           f"--wrap {shlex.quote(script)}")
            job = r.stdout.strip().split(";")[0]
            if not wait_until(lambda: run(HEAD, f"squeue -h -j {job} -o %T").stdout.strip() == "RUNNING", 300):
                self.skipTest("no free GPU within 5 minutes (customers' jobs)")
            report = lambda: run(node, f"sudo cat /scratch/slurm/{job}/.{job}/_tmp/report-{tag}").stdout
            self.assertTrue(wait_until(lambda: f"FILLED-{tag}" in report(), 120), report())
            other = in_job_or_skip(self, B, "fallocate -l 2G /tmp/x && echo WROTE")
            self.assertIn("WROTE", other.stdout, other.stderr)
        finally:
            if job:
                run(HEAD, f"sudo scancel {job}")

    def test_no_customer_has_spare_uids_to_give_files_to(self):
        # With a sub-UID range, a customer could chown a file to an unlimited UID inside a user namespace.
        users = [u for c in CONFIG["customers"].values() for u in (c.get("users") or {})]
        for host in hosts():
            for f in ("/etc/subuid", "/etc/subgid"):
                with self.subTest(host=host, file=f):
                    names = {line.split(":")[0] for line in run(host, f"cat {f}").stdout.splitlines() if line}
                    self.assertEqual(names & set(users), set())
            with self.subTest(host=host, file="/etc/login.defs"):
                defs = run(host, "grep -E '^SUB_[UG]ID_COUNT' /etc/login.defs").stdout.split()
                self.assertEqual(defs, ["SUB_UID_COUNT", "0", "SUB_GID_COUNT", "0"])
        r = in_job_or_skip(self, A, "touch /tmp/x; unshare --user --map-auto --map-root-user chown 1 /tmp/x 2>&1; "
                                    "stat -c 'OWNER %u' /tmp/x")
        self.assertIn(f"OWNER {run(HEAD, f'id -u {A}').stdout.strip()}", r.stdout, "the file changed owner")

    def test_any_other_uid_gets_a_small_default_limit(self):
        for node in NODES:
            with self.subTest(node=node):
                report = run(node, "sudo xfs_quota -x -c 'report -u -b -N -n' /scratch").stdout
                root = [line.split() for line in report.splitlines() if line.split()[:1] == ["#0"]]
                self.assertTrue(root, report)
                self.assertEqual(root[0][3], str(1024 * 1024), "the default limit is kept on UID 0's record")

    def test_the_jobs_limit_is_set_by_its_hook_and_cleared_when_it_ends(self):
        node = NODES[0]
        r = in_job_or_skip(self, ONE_GPU, "echo JOB=$SLURM_JOB_ID")
        job = re.search(r"JOB=(\d+)", r.stdout).group(1)
        log = run(node, f"sudo journalctl -t cluster-scratch --since -30min --no-pager -o cat").stdout
        line = re.search(rf"job {job}: \S+ limited to (\d+) GiB \(1 GPU\(s\)\), project (\d+)", log)
        self.assertIsNotNone(line, f"no limit logged for job {job}: {log[-500:]}")
        self.assertEqual(int(line.group(1)), gib_per_gpu(node))
        project = line.group(2)
        self.assertNotEqual(project, job, "the project ID must not be the (guessable) job ID")
        gone = lambda: run(node, f"sudo test -e /run/cluster-scratch/{job}").returncode != 0
        self.assertTrue(wait_until(gone, 60), "the job's record wasn't removed when it ended")
        report = run(node, "sudo xfs_quota -x -c 'report -p -b -N' /scratch").stdout
        limits = {l.split()[0].lstrip("#"): l.split()[3] for l in report.splitlines() if len(l.split()) >= 4}
        self.assertIn(limits.get(project, "0"), ("0", None), "the job's project limit wasn't cleared")

    def test_the_hook_reports_no_problems(self):
        for node in NODES:
            log = run(node, "sudo journalctl -t cluster-scratch --since -1day --no-pager -o cat").stdout
            bad = [l for l in log.splitlines() if re.search(r"failed|no job limit|nothing done|can't", l)]
            self.assertEqual(bad, [])


class AdoptedLogins(unittest.TestCase):
    def test_a_login_into_your_job_sees_its_tmp(self):
        marker = f"cluster-test-{uuid.uuid4().hex[:8]}"
        job = background_job(A, f"touch /tmp/{marker}; sleep 300")
        try:
            node = run(HEAD, f"squeue -h -j {job} -o %N").stdout.strip()
            r = ssh_login(A, f"ls /tmp", host=node)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn(marker, r.stdout.split())
        finally:
            run(HEAD, f"sudo scancel {job}")


if __name__ == "__main__":
    unittest.main()
