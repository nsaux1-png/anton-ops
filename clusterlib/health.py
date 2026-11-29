"""./cluster health (SOP-171): one screen of everything that should be true, and an exit code.

Each check returns (ok, detail). The parsing is kept apart from running commands, so it has code
tests (tests/code/test_health.py). Alerts (email) come later, with plan D34.
"""

import datetime
import re

HEAD_SERVICES = ["sshd", "firewalld", "chronyd", "munge", "mariadb", "slurmdbd", "slurmctld", "nfs-server", "squid"]
NODE_SERVICES = ["sshd", "chronyd", "cluster-egress", "munge", "slurmd"]
LOGIN_SERVICES = ["cluster-login-egress"]
GPU_NODE_SERVICES = ["nvidia-persistenced"]
TIMERS = {"cluster-billing-hourly": 2, "cluster-backup-binlogs": 2, "cluster-backup-nightly": 26,
          "cluster-tests-weekly": 24 * 8, "cluster-software-refresh": 26}       # how many hours since its last run before it's a problem
DISK_LIMIT_PERCENT = 85
BACKUP_MAX_HOURS = 26


def raid_ok(mdstat):
    """Every md array in /proc/mdstat has all its members ([UU], not [U_])."""
    states = re.findall(r"\[([U_]+)\]", mdstat)
    if not states:
        return False, "no RAID arrays found"
    bad = [s for s in states if "_" in s]
    return (not bad), ("all members in sync" if not bad else f"degraded: [{', '.join(bad)}]")


def disk_ok(df_line):
    """A `df --output=pcent,target` line: under DISK_LIMIT_PERCENT full."""
    pcent, target = df_line.split()[:2]
    used = int(pcent.rstrip("%"))
    return used < DISK_LIMIT_PERCENT, f"{target} {used}% full"


def backup_age_ok(newest_day, now):
    if not newest_day:
        return False, "no backups yet"
    made = datetime.datetime.combine(datetime.date.fromisoformat(newest_day), datetime.time(1, 30))
    hours = (now - made).total_seconds() / 3600
    return hours < BACKUP_MAX_HOURS, f"newest backup {newest_day} ({hours:.0f} h ago)"


def timer_ok(name, result, last_run, now):
    """A service run by a timer: its last run succeeded and wasn't too long ago."""
    if result != "success":
        return False, f"last run: {result or 'never'}"
    if last_run is None:
        return name == "cluster-tests-weekly", "hasn't run yet"
    hours = (now - last_run).total_seconds() / 3600
    return hours <= TIMERS[name], f"last run {hours:.1f} h ago, succeeded"


def nodes_ok(sinfo_lines):
    """`sinfo -h -N -o '%N %T'` lines: no node down, drained or failing."""
    bad = [line for line in sinfo_lines if re.search(r"down|drain|fail|unknown|not_responding", line.lower())]
    return (not bad), ("all nodes up" if not bad else "; ".join(bad))


GPU_LOG_PROBLEMS = re.compile(r"NVRM: Xid|fallen off the bus|\[Hardware Error\]")


def gpus_ok(nvidia_smi_list, expected):
    """`nvidia-smi -L` output: every GPU the node should have is there."""
    found = sum(1 for line in nvidia_smi_list.splitlines() if line.startswith("GPU "))
    return found == expected, f"{found} of {expected} GPUs"


def gpu_errors_ok(kernel_log):
    """Kernel log lines since boot: no NVIDIA Xid errors, no GPU fallen off the bus, no PCIe hardware errors
    (even corrected ones point at a riser or slot problem, as on douglas1 on 2026-10-20)."""
    problems = [line for line in kernel_log.splitlines() if GPU_LOG_PROBLEMS.search(line)]
    if not problems:
        return True, "none since boot"
    return False, f"{len(problems)} line(s) since boot, the first: {problems[0].strip()[:120]}"


def mount_ok(host_view, device):
    """`findmnt -n -o SOURCE <path>` as the host sees it (PID 1's mount namespace, not an SSH session's,
    which has its own: SOP-132), against the device that should be there."""
    found = host_view.strip()
    if not found:
        return False, "not mounted on the host"
    return found == device, (found if found == device else f"{found}, expected {device}")


NVME_WORN_PERCENT = 80      # NVMe "Percentage Used" (of its rated writes) worth replacing it before it fails


def disk_wear_ok(health_output, attributes_output):
    """A disk from smartctl -H and -A: SMART's own verdict, and for NVMe its critical warnings, media errors
    and wear (Percentage Used)."""
    import re
    if "PASSED" not in health_output and "OK" not in health_output.split("SMART Health Status:")[-1][:20]:
        verdict = next((l.strip() for l in health_output.splitlines() if "result" in l or "Status" in l), "no verdict")
        return False, f"SMART: {verdict}"
    warning = re.search(r"Critical Warning:\s*(0x[0-9a-fA-F]+)", attributes_output)
    if warning and int(warning.group(1), 16) != 0:
        return False, f"NVMe critical warning {warning.group(1)}"
    errors = re.search(r"Media and Data Integrity Errors:\s*([\d,]+)", attributes_output)
    if errors and int(errors.group(1).replace(",", "")) > 0:
        return False, f"{errors.group(1)} media errors"
    used = re.search(r"Percentage Used:\s*(\d+)%", attributes_output)
    if used and int(used.group(1)) >= NVME_WORN_PERCENT:
        return False, f"worn: {used.group(1)}% of its rated writes used"
    return True, f"healthy{', ' + used.group(1) + '% worn' if used else ''}"


def summary(results):
    """[(area, check, ok, detail)] as text lines, and whether everything is fine."""
    width = max([len(f"{a}: {c}") for a, c, _, _ in results] + [10])
    lines = [f"{'OK  ' if ok else 'FAIL'}  {(a + ': ' + c).ljust(width)}  {detail}" for a, c, ok, detail in results]
    problems = sum(1 for r in results if not r[2])
    lines.append("All healthy." if not problems else f"{problems} problem(s).")
    return lines, problems == 0
