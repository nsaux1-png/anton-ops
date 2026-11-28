"""SOP-108: admin logins. Every machine has exactly the keys in config/admins.yml, in root-owned files;
nobody logs in with a password or as root, and a key someone adds to their own ~/.ssh is ignored.

The refusals are checked the way an outsider meets them: real SSH connections, through the office's
public address too, must be offered nothing but publickey.
"""

import os
import re
import shlex
import subprocess
import tempfile
import unittest
import uuid

import yaml

from helpers import REPO, head, hosts, run, var

HEAD = head()
with open(os.path.join(REPO, "config", "admins.yml")) as f:
    ADMINS = yaml.safe_load(f)["admins"]
HEAD_ADMIN = var(HEAD, "head_admin")
PUBLIC = (var(HEAD, "public_ssh_address"), var(HEAD, "public_ssh_port"))
OUTSIDE, OFFICE, CLUSTER = "203.0.113.5", "192.168.5.50", "172.16.50.99"   # made-up client addresses


def blob(key):
    return " ".join(key.split()[:2])


def keys_in(host, account):
    out = run(host, f"sudo cat /etc/ssh/authorized_keys/{account}").stdout
    return sorted(blob(line) for line in out.splitlines() if line.strip() and not line.startswith("#"))


def head_admin_key():
    return blob(run(HEAD, f"cat ~{HEAD_ADMIN}/.ssh/id_ed25519.pub").stdout)


def sshd_settings(host, user, addr):
    out = run(host, f"sudo sshd -T -C user={user},host=test,addr={addr}").stdout
    return dict(line.split(" ", 1) for line in out.splitlines() if " " in line)


def offered_methods(address, port, user):
    """The login methods sshd offers a client with no key: what someone guessing passwords meets."""
    r = subprocess.run(["ssh", "-p", str(port), "-o", "BatchMode=yes", "-o", "PubkeyAuthentication=no",
                        "-o", "PreferredAuthentications=password,keyboard-interactive",
                        "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
                        "-o", "ConnectTimeout=10", "-o", "LogLevel=ERROR", f"{user}@{address}", "true"],
                       capture_output=True, text=True, timeout=60)
    m = re.search(r"Permission denied \(([^)]*)\)", r.stderr)
    return set(m.group(1).split(",")) if m else f"no answer: {r.stderr.strip()!r}"


def login_with(key, user, address="localhost"):
    return subprocess.run(["ssh", "-i", key, "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
                           "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
                           "-o", "ConnectTimeout=10", "-o", "LogLevel=ERROR", f"{user}@{address}", "true"],
                          capture_output=True, text=True, timeout=60)


def new_key(folder):
    key = os.path.join(folder, "key")
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "test", "-f", key], check=True)
    with open(key + ".pub") as f:
        return key, f.read().strip()


class Keys(unittest.TestCase):
    def test_every_machine_has_exactly_the_listed_admin_keys(self):
        for host in hosts():
            for account, a in ADMINS.items():
                with self.subTest(host=host, account=account):
                    want = [blob(k) for k in a["keys"]]
                    if host != HEAD and account == HEAD_ADMIN:
                        want.append(head_admin_key())
                    self.assertEqual(keys_in(host, account), sorted(want))

    def test_key_files_are_root_owned_and_not_writable_by_anyone_else(self):
        for host in hosts():
            with self.subTest(host=host):
                self.assertEqual(run(host, "stat -c '%U:%G %a' /etc/ssh/authorized_keys").stdout.strip(), "root:root 755")
                for account in ADMINS:
                    out = run(host, f"sudo stat -c '%U:%G %a' /etc/ssh/authorized_keys/{account}").stdout.strip()
                    self.assertEqual(out, "root:root 644", account)

    def test_there_is_no_key_file_for_root(self):
        for host in hosts():
            with self.subTest(host=host):
                self.assertNotEqual(run(host, "sudo test -e /etc/ssh/authorized_keys/root").returncode, 0)

    def test_no_admin_key_is_also_a_customers_key(self):
        admin = {blob(k) for a in ADMINS.values() for k in a["keys"]} | {head_admin_key()}
        for host in hosts():
            out = run(host, "sudo find /etc/ssh/authorized_keys -type f -printf '%f\\n'").stdout.split()
            for name in set(out) - set(ADMINS):
                with self.subTest(host=host, user=name):
                    self.assertFalse(set(keys_in(host, name)) & admin, f"{name} has an admin key")


class Settings(unittest.TestCase):
    def test_keys_only_and_no_root_for_everyone_from_everywhere(self):
        want = {"passwordauthentication": "no", "kbdinteractiveauthentication": "no", "permitrootlogin": "no",
                "gssapiauthentication": "no", "authorizedkeysfile": "/etc/ssh/authorized_keys/%u"}
        for host in hosts():
            for user in (HEAD_ADMIN, "root", "zz01", "nosuchuser"):
                for addr in (OUTSIDE, OFFICE, CLUSTER, "127.0.0.1"):
                    with self.subTest(host=host, user=user, addr=addr):
                        got = sshd_settings(host, user, addr)
                        self.assertEqual({k: got.get(k) for k in want}, want)

    def test_fail2ban_never_bans_the_head_nodes_own_addresses(self):
        # The refused logins below come from them. Banning the public address would only stop anton
        # reaching itself; outsiders arrive from their own addresses.
        out = run(HEAD, "sudo fail2ban-client get sshd ignoreip").stdout
        for address in (var(HEAD, "upstream_ip"), PUBLIC[0], var(HEAD, "cluster_network")):
            self.assertIn(address, out)


class Refusals(unittest.TestCase):
    def test_passwords_are_not_even_offered_anywhere(self):
        targets = [(var(HEAD, "upstream_ip"), 22), PUBLIC] + [(var(h, "cluster_ip"), 22) for h in hosts()]
        for address, port in targets:
            for user in (HEAD_ADMIN, "root", "nosuch" + uuid.uuid4().hex[:6]):
                with self.subTest(address=address, port=port, user=user):
                    self.assertEqual(offered_methods(address, port, user), {"publickey"})

    def test_root_cannot_log_in_even_with_a_key_in_its_file(self):
        with tempfile.TemporaryDirectory() as d:
            key, pub = new_key(d)
            run(HEAD, "sudo tee /etc/ssh/authorized_keys/root >/dev/null", input=pub + "\n")
            try:
                r = login_with(key, "root")
                self.assertNotEqual(r.returncode, 0, "root logged in over SSH")
            finally:
                run(HEAD, "sudo rm -f /etc/ssh/authorized_keys/root")

    def test_a_key_an_admin_adds_to_their_own_ssh_folder_is_ignored(self):
        own = f"~{HEAD_ADMIN}/.ssh/authorized_keys"
        before = run(HEAD, f"cat {own} 2>/dev/null; echo \"exit=$?\"").stdout
        existed = before.rstrip().endswith("exit=0")
        with tempfile.TemporaryDirectory() as d:
            key, pub = new_key(d)
            run(HEAD, f"echo {shlex.quote(pub)} >> {own} && chmod 600 {own}")
            try:
                r = login_with(key, HEAD_ADMIN)
                self.assertNotEqual(r.returncode, 0, "a key in ~/.ssh/authorized_keys still works")
            finally:
                if existed:
                    run(HEAD, f"grep -vxF {shlex.quote(pub)} {own} > {own}.tmp; mv {own}.tmp {own}; chmod 600 {own}")
                else:
                    run(HEAD, f"rm -f {own}")
        self.assertNotIn(blob(pub), run(HEAD, f"cat {own} 2>/dev/null").stdout, "test key left behind")

    def test_an_unlisted_key_is_refused_for_an_admin(self):
        with tempfile.TemporaryDirectory() as d:
            key, _ = new_key(d)
            self.assertNotEqual(login_with(key, HEAD_ADMIN).returncode, 0)

    def test_a_fresh_login_with_the_head_nodes_key_works_on_the_other_machines(self):
        for host in hosts():
            if host == HEAD:
                continue
            with self.subTest(host=host):
                r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ControlPath=none", "-o", "ConnectTimeout=10",
                                    host, "true"], capture_output=True, text=True, timeout=60)
                self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
