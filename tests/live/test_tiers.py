"""The job tiers and limits in layers (slurm-design.md section 7, SOP-153/154), on the real cluster.

Tiers: four partitions on the same GPUs. A tier is a price multiplier, carried in each partition's Slurm
billing weights; gpu-low can be stopped (preempted) by the others; gpu-high and gpu-debug have queue limits.
Limits: test user zz06 (c0002) has its own: 10 GPUs, 2 jobs queued, 1 day per job.

Expected values are worked out here from config/rates.yml, config/customers.yml and slurm_common's defaults,
not by the code that sets them. Tests that need free GPUs skip, saying so, when customers' jobs hold them.
"""

import json
import os
import re
import shlex
import unittest
import uuid
from decimal import Decimal

import yaml

from helpers import REPO, head, hosts, run, var, wait_until

HEAD = head()
NODE = hosts("gpu_nodes")[0]
with open(os.path.join(REPO, "config", "rates.yml")) as f:
    RATES = yaml.safe_load(f)
with open(os.path.join(REPO, "ansible", "roles", "slurm_common", "defaults", "main.yml")) as f:
    SLURM = yaml.safe_load(f)
with open(os.path.join(REPO, "config", "customers.yml")) as f:
    CUSTOMERS = yaml.safe_load(f)["customers"]
PARTITIONS = {p["name"]: p for p in SLURM["slurm_partitions"]}
PAYER, LIMITED, OTHER = "zz03", "zz06", "zz01"      # zz03 and zz06 are c0002 (default prices); zz01 is c0001


def as_user(user, command, timeout=300):
    return run(HEAD, f"sudo -u {user} bash -lc {shlex.quote('cd ~ && ' + command)}", timeout=timeout)


def submit(user, options, script="true"):
    """(job ID or None, sbatch's output)."""
    r = as_user(user, f"sbatch --parsable --job-name=cluster-test-tiers {options} --wrap {shlex.quote(script)}")
    return (r.stdout.strip().split(";")[0] if r.returncode == 0 else None), r.stdout + r.stderr


def cancel(*jobs):
    for job in jobs:
        if job:
            run(HEAD, f"sudo scancel {job}")


def state(job):
    return run(HEAD, f"squeue -h -j {job} -o %T").stdout.strip()


def units_of(job):
    """The billing units Slurm gave a finished job, from its accounting record."""
    def read():
        lines = run(HEAD, f"sudo sacct -n -X -P -j {job} -o AllocTRES,End").stdout.split()
        if not lines or lines[-1].split("|")[1] in ("", "Unknown", "None"):
            return None
        return int(float(dict(t.split("=", 1) for t in lines[-1].split("|")[0].split(",") if "=" in t)["billing"]))
    return wait_until(read, seconds=240, every=5)


def node_is_idle():
    return run(HEAD, f"squeue -h -w {NODE} -t running -o %i").stdout.strip() == ""


class Partitions(unittest.TestCase):
    def test_four_tiers_with_their_settings(self):
        for name, p in PARTITIONS.items():
            with self.subTest(partition=name):
                out = run(HEAD, f"scontrol show partition {name} -o").stdout
                self.assertIn(f"PriorityTier={p['priority_tier']}", out)
                self.assertIn(f"PriorityJobFactor={p['job_factor']}", out)
                self.assertIn(f"PreemptMode={'REQUEUE' if p.get('preempt') else 'OFF'}", out)
                self.assertIn(f"QoS={p['qos']}" if p.get("qos") else "QoS=N/A", out)
                self.assertIn(f"Default={'YES' if name == SLURM['slurm_default_partition'] else 'NO'}", out)
                if p.get("preempt"):
                    self.assertIn(f"GraceTime={SLURM['slurm_preempt_grace_seconds']}", out)

    def test_each_tiers_gpu_costs_units_per_gpu_times_its_multiplier(self):
        for name in PARTITIONS:
            with self.subTest(partition=name):
                out = run(HEAD, f"scontrol show partition {name} -o").stdout
                units = Decimal(str(RATES["tiers"][name])) * RATES["units_per_gpu"]
                self.assertRegex(out, rf"TRESBillingWeights=\S*GRES/gpu={int(units)}\b")

    def test_preemption_is_by_tier_and_requeues(self):
        out = run(HEAD, "scontrol show config").stdout
        self.assertRegex(out, r"PreemptType\s*=\s*preempt/partition_prio")
        self.assertRegex(out, r"PreemptMode\s*=\s*REQUEUE")

    def test_the_tiers_queue_limits(self):
        out = run(HEAD, "sudo sacctmgr -nP show qos format=name,grpsubmit,maxsubmitpu,grptres,maxtres,flags").stdout
        qos = {line.split("|")[0]: line.split("|") for line in out.splitlines()}
        gpus = sum(int(var(n, "gpu_count")) for n in hosts("gpu_nodes"))
        self.assertEqual(qos["part-gpu-high"][1:3], [str(gpus), "3"], "one high job per GPU in all, 3 per user")
        self.assertEqual(qos["part-gpu-debug"][2:5], ["1", "gres/gpu=2", "gres/gpu=1"])
        for name in ("part-gpu-high", "part-gpu-debug"):
            self.assertIn("DenyOnLimit", qos[name][5])


class Charges(unittest.TestCase):
    def test_a_job_in_each_tier_is_billed_its_multiple_and_charged_for_it(self):
        today = __import__("datetime").date.today().isoformat()
        prices = [p for p in RATES["prices"] if str(p["from"]) <= today][-1]
        unit_hour = int(Decimal(str(prices["gpu_hour"][RATES["partitions"]["gpu"]])) * 1_000_000) // RATES["units_per_gpu"]
        jobs = {}
        try:
            for name in PARTITIONS:
                job, out = submit(PAYER, f"-p {name} --gpus=1 --time=5", "sleep 5")
                self.assertIsNotNone(job, f"{name}: {out}")
                jobs[name] = job
                if not wait_until(lambda: state(job) in ("", "COMPLETING"), seconds=600, every=5):
                    self.skipTest(f"{name}: job {job} didn't run within 10 minutes (customers' jobs hold the GPUs)")
            self.assertEqual(run(HEAD, "sudo /usr/local/sbin/cluster-billing hourly", timeout=300).returncode, 0)
            usage = {str(r["job_id"]): r for r in json.loads(as_user(PAYER, "/usr/local/bin/myusage --json").stdout)}
            for name, job in jobs.items():
                with self.subTest(partition=name):
                    units = units_of(job)
                    self.assertEqual(Decimal(units), Decimal(str(RATES["tiers"][name])) * RATES["units_per_gpu"])
                    row = usage[job]
                    self.assertEqual(row["charged"], units * row["charged_seconds"] * unit_hour // 3600)
        finally:
            cancel(*jobs.values())


class QueueLimits(unittest.TestCase):
    def test_at_most_three_high_jobs_per_user(self):
        held = []
        try:
            for _ in range(3):
                job, out = submit(OTHER, "-p gpu-high --gpus=1 --time=5 --hold")
                self.assertIsNotNone(job, out)
                held.append(job)
            job, out = submit(OTHER, "-p gpu-high --gpus=1 --time=5 --hold")
            held.append(job)
            self.assertIsNone(job, "a 4th high-priority job was accepted")
            self.assertRegex(out, r"(?i)QOS|limit")
        finally:
            cancel(*held)

    def test_debug_one_gpu_two_hours_one_job(self):
        job, out = submit(OTHER, "-p gpu-debug --gpus=2 --time=5 --hold")
        cancel(job)
        self.assertIsNone(job, "a 2-GPU debug job was accepted")
        job, out = submit(OTHER, "-p gpu-debug --gpus=1 --time=03:00:00 --hold")
        cancel(job)
        self.assertIsNone(job, "a 3-hour debug job was accepted")
        first, out = submit(OTHER, "-p gpu-debug --gpus=1 --time=5 --hold")
        try:
            self.assertIsNotNone(first, out)
            second, out = submit(OTHER, "-p gpu-debug --gpus=1 --time=5 --hold")
            cancel(second)
            self.assertIsNone(second, "a second debug job was accepted")
        finally:
            cancel(first)


class LimitsInLayers(unittest.TestCase):
    def test_the_users_own_queue_limit(self):
        limit = CUSTOMERS["c0002"]["users"][LIMITED]["max_queued_jobs"]
        held = []
        try:
            for _ in range(limit):
                job, out = submit(LIMITED, "--gpus=1 --time=5 --hold")
                self.assertIsNotNone(job, out)
                held.append(job)
            job, out = submit(LIMITED, "--gpus=1 --time=5 --hold")
            held.append(job)
            self.assertIsNone(job, f"job {limit + 1} was accepted, over {LIMITED}'s own limit of {limit}")
            self.assertRegex(out, r"(?i)limit|policy")
        finally:
            cancel(*held)

    def test_the_users_own_job_length(self):
        days = CUSTOMERS["c0002"]["users"][LIMITED]["max_job_days"]
        job, out = submit(LIMITED, f"--gpus=1 --time={days + 1}-00:00:00 --hold")
        try:
            if job:   # refused at submission, or held with the limit as its reason: either way it never runs
                run(HEAD, f"sudo scontrol release {job}")
                reason = wait_until(lambda: (lambda r: r if r and r not in ("None", "JobHeldUser") else None)(
                    run(HEAD, f"squeue -h -j {job} -o %r").stdout.strip()), seconds=60)
                self.assertRegex(reason or "", r"(?i)wall|time", out)
                self.assertEqual(state(job), "PENDING")
        finally:
            cancel(job)


class Preemption(unittest.TestCase):
    def test_a_low_job_gets_sigterm_and_is_requeued_for_a_normal_one(self):
        if not node_is_idle():
            self.skipTest(f"{NODE} is running customers' jobs: the test needs every GPU")
        gpus = int(var(NODE, "gpu_count"))
        tag = uuid.uuid4().hex[:8]
        # What the guide tells customers: on SIGTERM save a checkpoint, then keep going until Slurm stops the
        # job at the end of the grace time and puts it back in the queue.
        script = (f"trap 'echo TERM-{tag} >> ~/cluster-test-preempt-{tag}' TERM; "
                  f"echo START-{tag} >> ~/cluster-test-preempt-{tag}; while true; do sleep 1000 & wait $!; done")
        low, out = submit(LIMITED, f"-p gpu-low --gpus={gpus} --time=30 --requeue", script)
        normal = None
        try:
            self.assertIsNotNone(low, out)
            if not wait_until(lambda: state(low) == "RUNNING", seconds=120):
                self.skipTest(f"the low job didn't get all {gpus} GPUs (someone else's job started)")
            normal, out = submit(OTHER, "--gpus=1 --time=5", "true")
            self.assertIsNotNone(normal, out)
            grace = SLURM["slurm_preempt_grace_seconds"]
            self.assertTrue(wait_until(lambda: state(normal) in ("", "RUNNING", "COMPLETING"), seconds=grace + 300),
                            "the normal job never started: the low one wasn't preempted")
            log = as_user(LIMITED, f"cat ~/cluster-test-preempt-{tag}").stdout
            self.assertIn(f"TERM-{tag}", log, "the low job didn't get SIGTERM first")
            restarts = run(HEAD, f"scontrol show job {low} -o").stdout
            self.assertRegex(restarts, r"Restarts=[1-9]", "the low job wasn't requeued")
        finally:
            cancel(low, normal)
            as_user(LIMITED, f"rm -f ~/cluster-test-preempt-{tag}")


if __name__ == "__main__":
    unittest.main()
