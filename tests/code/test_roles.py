"""Every command or shell task in the Ansible roles can be seen by ./cluster apply's preview.

The preview (and the "settled" check after an apply) runs Ansible in check mode, which skips command and
shell tasks. A change made only by such a task is invisible there: the preview says "Nothing to change"
and the apply never runs (found by SOP-107's proof run, 2026-10-21). So each one must be one of:
- read-only (changed_when: false)
- run in the preview itself (check_mode: false), the tool doing its own --check
- guarded by creates/removes, which check mode reports
- explicitly real-run only (when: not ansible_check_mode), which the second rule covers
- gated on a check task that reports the pending change in check mode (changed_when: ansible_check_mode and ...)

Second rule, for any module: a task that runs only for real must follow a change the preview shows
("... is changed and not ansible_check_mode"), only wait, or be listed in REAL_RUN_ONLY with the reason.
The usual first-run guard, "not (ansible_check_mode and X is changed)", still runs in later previews.
Handlers are exempt: one runs only when a task notifies it, and that task shows in the preview.
"""

import glob
import os
import re
import unittest

import yaml

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
COMMANDS = {"ansible.builtin.command", "ansible.builtin.shell", "command", "shell"}
WAITS = {"ansible.builtin.wait_for", "wait_for"}
REAL_RUN_ONLY = {
    ("billing", "Ledger tables"): "follows the billing code the preview shows; only adds missing tables",
    ("billing", "Prices and Slurm credit limits"): "follows the config the preview shows; the hourly run repeats it",
    ("scratch", "Mount /scratch again with quotas, with slurmd stopped"):
        "stops slurmd and remounts: never in a preview; the preview shows the fstab change and stops at the "
        "drained-and-idle check first",
    ("nvidia_driver", "Reboot to load the driver (only where nvidia_driver_auto_reboot is true)"):
        "a reboot is never previewed; off by default (ops log 2026-10-19-step2-gpu-driver)",
}


class RoleLoader(yaml.SafeLoader):
    """YAML as Ansible reads it: !unsafe marks a string that isn't templated."""


RoleLoader.add_constructor("!unsafe", lambda loader, node: loader.construct_scalar(node))


def flatten(tasks):
    for t in tasks or []:
        yield t
        for part in ("block", "rescue", "always"):
            yield from flatten(t.get(part))


def text(value):
    return " ".join(map(str, value)) if isinstance(value, list) else str(value or "")


def blind_tasks(tasks):
    """Names of command/shell tasks whose changes a check-mode preview can't see."""
    tasks = list(flatten(tasks))
    registered = {t["register"]: t for t in tasks if "register" in t}
    blind = []
    for t in tasks:
        module = next((k for k in t if k in COMMANDS), None)
        if module is None:
            continue
        args = dict(t.get("args") or {})
        if isinstance(t[module], dict):
            args.update(t[module])
        when = text(t.get("when"))
        gates = [registered[name] for name in registered if re.search(rf"\b{re.escape(name)}\b", when)]
        if (t.get("changed_when") in (False, "false")
                or t.get("check_mode") is False
                or "creates" in args or "removes" in args
                or re.search(r"\bnot ansible_check_mode\b", when)
                or any("ansible_check_mode" in text(g.get("changed_when")) for g in gates)):
            continue
        blind.append(t.get("name", "(unnamed)"))
    return blind


def real_run_only(role, tasks):
    """Names of tasks that run only for real, without a reason the preview can do without them."""
    found = []
    for t in flatten(tasks):
        when = text(t.get("when"))
        if not re.search(r"\bnot ansible_check_mode\b", when):
            continue
        if "is changed" in when or any(k in WAITS for k in t) or (role, t.get("name")) in REAL_RUN_ONLY:
            continue
        found.append(t.get("name", "(unnamed)"))
    return found


def role_files(kind):
    return sorted(glob.glob(os.path.join(REPO, "ansible", "roles", "*", kind, "*.yml")))


def load(path):
    with open(path) as f:
        return yaml.load(f, Loader=RoleLoader)


class PreviewSeesEveryCommand(unittest.TestCase):
    def test_every_role(self):
        files = sorted(glob.glob(os.path.join(REPO, "ansible", "roles", "*", "tasks", "*.yml")))
        self.assertTrue(files)
        for path in files:
            with self.subTest(file=os.path.relpath(path, REPO)):
                with open(path) as f:
                    self.assertEqual(blind_tasks(yaml.load(f, Loader=RoleLoader)), [])

    def test_tasks_that_run_only_for_real_have_a_reason(self):
        for path in role_files("tasks"):
            role = path.split(os.sep)[-3]
            with self.subTest(file=os.path.relpath(path, REPO)):
                self.assertEqual(real_run_only(role, load(path)), [])

    def test_the_second_rule_catches_an_unexplained_real_run_only_task(self):
        tasks = [
            {"name": "start it", "ansible.builtin.systemd": {"name": "x"}, "when": "not ansible_check_mode"},
            {"name": "after a change", "ansible.builtin.service": {"name": "x"},
             "when": "zone is changed and not ansible_check_mode"},
            {"name": "first-run guard", "ansible.builtin.systemd": {"name": "x"},
             "when": "not (ansible_check_mode and pkg is changed)"},
            {"name": "wait", "ansible.builtin.wait_for": {"port": 1}, "when": "not ansible_check_mode"},
        ]
        self.assertEqual(real_run_only("somerole", tasks), ["start it"])

    def test_no_templated_parameter_names(self):
        """Ansible templates values, not names: '{{ item.kind }}: ...' reaches the module as a literal name
        (slurm_node's firewall task, 2026-10-21). A first-run preview often skips such a task, so check here."""
        for path in role_files("tasks") + role_files("handlers"):
            with self.subTest(file=os.path.relpath(path, REPO)):
                bad = [t.get("name") for t in flatten(load(path))
                       for k, v in t.items() if isinstance(v, dict) and any("{{" in str(name) for name in v)]
                self.assertEqual(bad, [])

    def test_mounts_go_through_the_host(self):
        """ansible.posix.mount with state mounted, unmounted, remounted or absent mounts in whatever namespace
        Ansible runs in. Over SSH that's sshd's own (ProtectProc, SOP-142), so the mount never reached the host
        or slurmd (/scratch on douglas1, 2026-10-21). Write fstab (state: present) and start the systemd mount
        unit; a shell mount or umount runs under nsenter -t 1 -m."""
        for path in role_files("tasks") + role_files("handlers"):
            with self.subTest(file=os.path.relpath(path, REPO)):
                bad = []
                for t in flatten(load(path)):
                    for key in ("ansible.posix.mount", "mount"):
                        if isinstance(t.get(key), dict) and t[key].get("state", "mounted") != "present":
                            bad.append(t.get("name"))
                    for key in COMMANDS:
                        cmd = t.get(key)
                        cmd = cmd.get("cmd", "") if isinstance(cmd, dict) else str(cmd or "")
                        if re.search(r"\bu?mount\b", cmd) and "nsenter -t 1 -m" not in cmd:
                            bad.append(t.get("name"))
                self.assertEqual(bad, [])

    def test_the_check_catches_a_blind_task(self):
        tasks = [
            {"name": "check", "ansible.builtin.command": "probe", "register": "probe",
             "changed_when": False, "check_mode": False},
            {"name": "fix", "ansible.builtin.command": "fix", "when": "probe.stdout == '0'"},
            {"name": "always", "ansible.builtin.shell": "echo hi"},
        ]
        self.assertEqual(blind_tasks(tasks), ["fix", "always"])

    def test_the_allowed_shapes_pass(self):
        tasks = [
            {"name": "read-only", "ansible.builtin.command": "probe", "changed_when": False},
            {"name": "own check", "ansible.builtin.command": "tool --check", "check_mode": False,
             "register": "tool", "changed_when": "tool.stdout | length > 0"},
            {"name": "made once", "ansible.builtin.shell": "make-key", "args": {"creates": "/etc/key"}},
            {"name": "real run only", "ansible.builtin.command": "sync", "when": "not ansible_check_mode"},
            {"name": "check", "ansible.builtin.command": "probe", "register": "probe", "check_mode": False,
             "changed_when": "ansible_check_mode and probe.stdout == '0'"},
            {"name": "gated fix", "ansible.builtin.command": "fix", "when": "probe.stdout == '0'"},
            {"name": "in a block", "block": [
                {"name": "inner", "ansible.builtin.command": "probe", "changed_when": False}]},
        ]
        self.assertEqual(blind_tasks(tasks), [])


if __name__ == "__main__":
    unittest.main()
